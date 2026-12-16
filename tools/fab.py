#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Generate JLCPCB production files with kicad-cli and the Python standard library.

Reproduces the output of the Fabrication Toolkit KiCad plugin
(https://github.com/bennymeg/Fabrication-Toolkit) and reads the same
fabrication-toolkit-options.json, so the plugin and `make fab` stay in step:

    production/<ARCHIVE_NAME>.zip   Gerbers and drill files
    production/bom.csv              JLC BOM (grouped, LCSC part numbers)
    production/positions.csv        JLC placement (CPL)
    production/designators.csv      reference designator counts
    production/netlist.ipc          IPC-D-356 netlist

Usage: uv run --script tools/fab.py [--kicad-cli PATH] [--output DIR] BOARD.kicad_pcb
"""

import argparse
import csv
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter
from dataclasses import astuple, dataclass, field
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
NM = 1_000_000  # KiCad internal units per mm
BOM_ROW_LIMIT = 200
STANDARD_LAYERS = [
    "F.Cu", "B.Cu", *(f"In{i}.Cu" for i in range(1, 31)),
    "F.SilkS", "B.SilkS", "F.Mask", "B.Mask", "F.Paste", "B.Paste", "Edge.Cuts",
]
CANONICAL = {"F.SilkS": "F.Silkscreen", "B.SilkS": "B.Silkscreen"}  # names kicad-cli expects
DEFAULT_OPTIONS = {
    "ARCHIVE_NAME": "${TITLE}_${REVISION}", "EXTRA_LAYERS": "", "ALL_ACTIVE_LAYERS": False,
    "EXTEND_EDGE_CUT": False, "ALTERNATIVE_EDGE_CUT": False,
    "AUTO TRANSLATE": True, "AUTO FILL": True, "EXCLUDE DNP": False,
}


# --- KiCad s-expressions ---------------------------------------------------------

TOKEN = re.compile(r'\s*(?:(?P<open>\()|(?P<close>\))|"(?P<string>(?:[^"\\]|\\.)*)"|(?P<atom>[^\s()"]+))')


def parse_sexpr(text):
    """Nested lists of strings; quoted strings are unescaped."""
    stack, current, pos = [], [], 0
    while (m := TOKEN.match(text, pos)) and m.end() > pos:
        pos = m.end()
        match m.lastgroup:
            case "open":
                stack.append(current)
                current = []
            case "close":
                done, current = current, stack.pop()
                current.append(done)
            case "string":
                current.append(re.sub(r"\\(.)", lambda e: "\n" if e[1] == "n" else e[1], m["string"]))
            case "atom":
                current.append(m["atom"])
    return current[0]


def children(node, name):
    return [c for c in node[1:] if isinstance(c, list) and c and c[0] == name]


def child(node, name):
    return next(iter(children(node, name)), None) if node is not None else None


def to_nm(value):
    return round(float(value) * NM)


def angle_of(at):
    return float(at[3]) if len(at) > 3 else 0.0


# --- board model -----------------------------------------------------------------
# Coordinates are integer nanometres, as in KiCad; angles are degrees.

@dataclass(frozen=True, slots=True)
class Pad:
    shape: str
    x: int          # relative to the footprint, in its unrotated frame
    y: int
    angle: float    # absolute orientation on the board
    w: int
    h: int
    offset: tuple   # shape offset from the drill, in the pad's frame

    @classmethod
    def parse(cls, node):
        if node[3] == "custom":
            raise SystemExit("fab.py: custom-shaped pads are not supported")
        at, size = child(node, "at"), child(node, "size")
        off = child(child(node, "drill"), "offset")
        return cls(
            shape=node[3], x=to_nm(at[1]), y=to_nm(at[2]), angle=angle_of(at),
            w=to_nm(size[1]), h=to_nm(size[2]),
            offset=(to_nm(off[1]), to_nm(off[2])) if off else (0, 0),
        )


@dataclass(frozen=True, slots=True)
class Footprint:
    name: str
    nickname: str
    layer: str
    x: int
    y: int
    rot: float
    fields: dict
    attrs: frozenset
    pads: tuple = field(repr=False)

    @classmethod
    def parse(cls, node):
        nickname, _, name = node[1].rpartition(":")
        at = child(node, "at")
        attrs = set(attr[1:]) if (attr := child(node, "attr")) else set()
        if (dnp := child(node, "dnp")) is not None and dnp[1:] in ([], ["yes"]):
            attrs.add("dnp")
        return cls(
            name=name, nickname=nickname, layer=child(node, "layer")[1],
            x=to_nm(at[1]), y=to_nm(at[2]), rot=angle_of(at),
            fields={p[1]: p[2] for p in children(node, "property")},
            attrs=frozenset(attrs),
            pads=tuple(Pad.parse(p) for p in children(node, "pad")),
        )

    @property
    def ref(self):
        return self.fields.get("Reference", "").upper()

    @property
    def value(self):
        return self.fields.get("Value", "")

    @property
    def is_dnp(self):
        return "dnp" in self.fields or self.value.upper() == "DNP" or "dnp" in self.attrs

    def first_field(self, keys):
        return next((self.fields[k] for k in keys if k in self.fields), None)


# --- geometry (mirrors KiCad's integer maths) ------------------------------------------

def rotate(x, y, degrees):
    """KiCad's RotatePoint: y axis down, positive angles counter-clockwise on screen."""
    match degrees % 360.0:
        case 0.0: return x, y
        case 90.0: return y, -x
        case 180.0: return -x, -y
        case 270.0: return -y, x
    r = math.radians(degrees)
    return round(x * math.cos(r) + y * math.sin(r)), round(-x * math.sin(r) + y * math.cos(r))


def half_extent(pad, angle):
    match angle % 180.0:
        case 0.0: return pad.w // 2, pad.h // 2
        case 90.0: return pad.h // 2, pad.w // 2
    if pad.shape == "circle":
        return pad.w // 2, pad.w // 2
    c, s = abs(math.cos(math.radians(angle))), abs(math.sin(math.radians(angle)))
    return round((pad.w * c + pad.h * s) / 2), round((pad.w * s + pad.h * c) / 2)


@dataclass(frozen=True, slots=True)
class Box:
    left: int
    top: int
    right: int
    bottom: int

    def __or__(self, other):
        return Box(min(self.left, other.left), min(self.top, other.top),
                   max(self.right, other.right), max(self.bottom, other.bottom))

    @property
    def center(self):
        # BOX2I::GetCenter: C++ integer division truncates toward zero
        return (self.left + int((self.right - self.left) / 2),
                self.top + int((self.bottom - self.top) / 2))


def pad_box(fp, pad, frame):
    """Bounding box of a pad with the footprint turned to orientation `frame`."""
    angle = pad.angle - fp.rot + frame
    px, py = rotate(pad.x, pad.y, frame)
    ox, oy = rotate(*pad.offset, angle)
    cx, cy = fp.x + px + ox, fp.y + py + oy
    hx, hy = half_extent(pad, angle)
    return Box(cx - hx, cy - hy, cx + hx, cy + hy)


# --- the plugin's placement and BOM rules ----------------------------------------------

@dataclass(frozen=True, slots=True)
class Transformation:
    pattern: str
    rotation: float
    dx: float
    dy: float


def read_transformations(path):
    with path.open(newline="") as f:
        rows = list(csv.reader(line for line in f if not line.startswith("#")))
    return [Transformation(name, float(rot or 0), float(dx or 0), float(dy or 0))
            for name, rot, dx, dy in ((*row, "", "", "")[:4] for row in rows[1:] if row)]


def lookup(db, fp):
    for t in db:
        if re.search(t.pattern, fp.name):
            return t
    if fp.nickname:
        for t in db:
            if re.search(t.pattern, fp.nickname):
                return t
    return None


def lcsc_part(fp):
    if "dnp" in fp.fields:
        return "DNP"
    keys = [f"{s} {a}" for s in ("LCSC", "JLCPCB") for a in ("Part #", "Part", "PN", "P/N", "Part No.")]
    return fp.first_field([*keys, "LCSC", "JLC", "MPN", "Mpn", "mpn"])


def side_of(fp):
    """'top' or 'bottom', honouring a layer override field."""
    for key in ("FT Layer Override", "Layer Override", "LayerOverride"):
        match fp.fields.get(key, "")[:1]:
            case "b" | "B": return "bottom"
            case "t" | "T": return "top"
    return {"F.Cu": "top", "B.Cu": "bottom"}.get(fp.layer)


def rotation_offset(fp):
    v = fp.first_field(("FT Rotation Offset", "Rotation Offset", "RotOffset"))
    return float(v) if v else 0.0


def position_offset(fp):
    v = fp.first_field(("FT Position Offset", "Position Offset", "PosOffset"))
    if not v:
        return 0.0, 0.0
    x, y, *_ = v.split(",")
    return float(x), float(y)


def origin_type(fp):
    for key in ("FT Origin", "Origin"):
        if key in fp.fields:
            if (o := fp.fields[key].strip().capitalize()) in ("Anchor", "Center"):
                return o
            break
    return "Anchor" if "smd" in fp.attrs else "Center"


def position(fp):
    """Anchor for SMD parts, centre of the pads otherwise (as the plugin does)."""
    if origin_type(fp) == "Anchor" or not fp.pads:
        return fp.x, fp.y
    rotated = fp.rot % 90 != 0
    frame = 0.0 if rotated else fp.rot
    boxes = [pad_box(fp, pad, frame) for pad in fp.pads]
    box = boxes[0]
    for b in boxes[1:]:
        box |= b
    cx, cy = box.center
    if not rotated:
        return cx, cy
    rx, ry = cx - fp.x, cy - fp.y
    s, c = math.sin(fp.rot / 180 * math.pi), math.cos(fp.rot / 180 * math.pi)
    return fp.x + (rx * c + ry * s), fp.y + (-rx * s + ry * c)


def normalize_footprint(name):
    return re.sub(r"^(\w*_SMD:)?\w{1,4}_(\d+)_\d+Metric.*$", r"\2", name)


@dataclass(slots=True)
class Placement:
    designator: str
    mid_x: float
    mid_y: float
    rotation: float
    layer: str

    HEADER = ("Designator", "Mid X", "Mid Y", "Rotation", "Layer")


@dataclass(slots=True)
class BomLine:
    designator: str
    footprint: str
    quantity: int
    value: str
    lcsc: str

    HEADER = ("Designator", "Footprint", "Quantity", "Value", "LCSC Part #")


def placement(fp, designator, aux, auto_translate, db):
    px, py = position(fp)
    mid_x = (px - aux[0]) / 1000000.0
    mid_y = (py - aux[1]) * -1.0 / 1000000.0
    side, rot = side_of(fp), fp.rot
    t = lookup(db, fp) if auto_translate else None
    ox, oy = position_offset(fp)
    if t:
        ox, oy = ox + t.dx, oy + t.dy
    s, c = math.sin(rot / 180 * math.pi), math.cos(rot / 180 * math.pi)
    if side == "bottom":
        ox, oy = ox * c + oy * s, ox * s - oy * c
        rot = 180.0 - rot  # JLC wants rotation as seen from above
    else:
        ox, oy = ox * c - oy * s, ox * s + oy * c
    if t:
        rot += t.rotation
    return Placement(designator, mid_x + ox, mid_y + oy, (rot + rotation_offset(fp)) % 360.0, side)


def tables(footprints, aux, auto_translate, exclude_dnp, db):
    """Designator counts, placements and BOM lines, as the plugin builds them."""
    footprints = sorted(footprints, key=lambda f: f.ref)
    designators = Counter(fp.ref for fp in footprints)
    pos_left, bom_left = designators.copy(), designators.copy()

    def unique(ref, left):
        """Duplicate designators get _N suffixes, counting down, as in the plugin."""
        if left[ref] <= 1:
            return ref
        left[ref] -= 1
        return f"{ref}_{left[ref] + 1}"

    placements, bom = [], []
    for fp in footprints:
        if "exclude_from_pos_files" not in fp.attrs and not fp.is_dnp:
            placements.append(placement(fp, unique(fp.ref, pos_left), aux, auto_translate, db))
        if "exclude_from_bom" not in fp.attrs and not (exclude_dnp and fp.is_dnp):
            designator = unique(fp.ref, bom_left)
            footprint, part = normalize_footprint(fp.name), lcsc_part(fp)
            line = next((b for b in bom if b.footprint == footprint and b.lcsc == part
                         and b.value.upper() == fp.value.upper() and b.quantity < BOM_ROW_LIMIT), None)
            if line:
                line.designator += f", {designator}"
                line.quantity += 1
            else:
                bom.append(BomLine(designator, footprint, 1, fp.value, part))
    return designators, placements, bom


def write_csv(path, rows):
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(rows[0].HEADER)
        writer.writerows(astuple(r) for r in rows if "**" not in r.designator)


# --- names and variables -------------------------------------------------------------

def expand(text, variables):
    for _ in range(10):  # variables may refer to other variables
        new = re.sub(r"\$\{([^}]+)\}", lambda m: variables.get(m[1], m[0]), text)
        if new == text:
            break
        text = new
    return text


def project_variables(board, pro):
    variables = json.loads(pro.read_text()).get("text_variables", {}) if pro.exists() else {}
    tb = child(board, "title_block")
    get = lambda key: n[1] if (n := child(tb, key)) else ""
    titles = {"TITLE": get("title"), "REVISION": get("rev"), "COMPANY": get("company"),
              "ISSUE_DATE": get("date")}
    titles |= {f"COMMENT{c[1]}": c[2] for c in children(tb, "comment")} if tb else {}
    return variables | {k: expand(v, variables) for k, v in titles.items()}


def normalize_filename(name):
    return re.sub(r"[^\w\s\.\-]", "", name)


# --- main --------------------------------------------------------------------------

def run(*cmd):
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if result.returncode:
        sys.stderr.write(result.stdout)
        raise SystemExit(f"fab.py: command failed: {' '.join(map(str, cmd))}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board", type=Path)
    ap.add_argument("--kicad-cli", default=os.environ.get("KICAD_CLI", "kicad-cli"))
    ap.add_argument("--output", type=Path, help="output directory (default: production/ next to the board)")
    args = ap.parse_args()

    board_path = args.board.resolve()
    project = board_path.parent
    out = (args.output or project / "production").resolve()
    cli = args.kicad_cli

    options = DEFAULT_OPTIONS.copy()
    if (opt_path := project / "fabrication-toolkit-options.json").exists():
        options |= json.loads(opt_path.read_text())
    if options["EXTEND_EDGE_CUT"] or options["ALTERNATIVE_EDGE_CUT"]:
        raise SystemExit("fab.py: V-cut / alternative edge-cut options are not supported")

    board = parse_sexpr(board_path.read_text(encoding="utf-8"))
    aux_node = child(child(board, "setup"), "aux_axis_origin")
    aux = (to_nm(aux_node[1]), to_nm(aux_node[2])) if aux_node else (0, 0)
    enabled = [layer[1] for layer in child(board, "layers")[1:]]
    variables = project_variables(board, board_path.with_suffix(".kicad_pro"))

    layers = enabled if options["ALL_ACTIVE_LAYERS"] else [l for l in STANDARD_LAYERS if l in enabled]
    layers += [l for l in map(str.strip, options["EXTRA_LAYERS"].split(",")) if l and l not in layers]

    with tempfile.TemporaryDirectory(prefix="fab-") as tmpdir:
        tmp = Path(tmpdir)
        work, gerbers, tables_dir = tmp / "board", tmp / "gerbers", tmp / "tables"
        for d in (work, gerbers, tables_dir):
            d.mkdir()
        # Plot from a copy, so refilling zones never touches the real board; the
        # project file sits beside it so text variables resolve as they do in KiCad.
        plot_board = work / board_path.name
        shutil.copy(board_path, plot_board)
        for sibling in (board_path.with_suffix(".kicad_pro"), board_path.with_suffix(".kicad_sch")):
            if sibling.exists():
                shutil.copy(sibling, work)

        run(cli, "pcb", "export", "gerbers", "-o", gerbers,
            "-l", ",".join(CANONICAL.get(l, l) for l in layers),
            "--no-x2", "--subtract-soldermask", "--use-drill-file-origin",
            *(["--check-zones"] if options["AUTO FILL"] else []), plot_board)
        for job in gerbers.glob("*.gbrjob"):
            job.unlink()
        run(cli, "pcb", "export", "drill", "-o", f"{gerbers}{os.sep}",
            "--format", "excellon", "--drill-origin", "plot", "--excellon-units", "mm",
            "--excellon-zeros-format", "decimal", "--excellon-oval-format", "route",
            "--excellon-separate-th", "--generate-map", "--map-format", "gerberx2", plot_board)
        run(cli, "pcb", "export", "ipcd356", "-o", tables_dir / "netlist.ipc", plot_board)

        footprints = [Footprint.parse(n) for n in children(board, "footprint")]
        db = read_transformations(HERE / "jlc_transformations.csv")
        designators, placements, bom = tables(footprints, aux, options["AUTO TRANSLATE"],
                                              options["EXCLUDE DNP"], db)
        with (tables_dir / "designators.csv").open("w", encoding="utf-8-sig") as f:
            f.writelines(f"{ref}:{n}\n" for ref, n in designators.items())
        write_csv(tables_dir / "positions.csv", placements)
        write_csv(tables_dir / "bom.csv", bom)

        name = expand(options["ARCHIVE_NAME"], variables).strip()
        archive = normalize_filename("_".join(f"{name}.zip".split()))
        with zipfile.ZipFile(tables_dir / archive, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(gerbers.iterdir()):
                z.write(f, f.name)

        # Like the plugin: keep a timestamped copy of this run in backups/, then
        # overwrite same-named files in the output folder and leave others alone.
        stamp = datetime.now().strftime("%Y-%m-%d %H-%M-%S")
        (out / "backups").mkdir(parents=True, exist_ok=True)
        shutil.make_archive(str(out / "backups" / normalize_filename("_".join(f"{name} {stamp}".split()))),
                            "zip", tables_dir)
        for f in tables_dir.iterdir():
            shutil.copy(f, out / f.name)

    parts = sum(b.quantity for b in bom if "**" not in b.designator)
    print(f"fab: wrote {archive}, bom.csv, positions.csv, designators.csv, netlist.ipc to {out}")
    print(f"fab: {parts} BOM parts in {len(bom)} lines, {len(placements)} placements")


if __name__ == "__main__":
    main()

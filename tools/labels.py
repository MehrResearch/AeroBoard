#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Check and place silkscreen reference labels.

    labels.py check BOARD.kicad_pcb
        Report front-silkscreen text that touches pads, sits on another part, overlaps
        other text or silkscreen lines, runs off the board, or (for reference labels)
        is closer to another part than to its own. Exits 0; pass --strict to fail.

    labels.py place BOARD.kicad_pcb [--keep REF ...] [--show REF ...]
        Move each visible reference label to the best clear spot beside its part,
        keeping equivalent parts (same footprint, value and orientation) on the same
        side where possible. --show un-hides labels first; --keep leaves labels where
        they are. Rewrites the board; review the result in KiCad before committing.

Text size is estimated from KiCad's stroke font (about 0.84 em per character), which
matches plotted silkscreen to within about 0.05 mm.
"""

import argparse
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from fab import child, children, parse_sexpr

CHAR_W = 0.84        # stroke-font advance per character, in units of text width
PAD_CLR = 0.2        # label to copper pad
TEXT_CLR = 0.3       # label to other text
SILK_CLR = 0.15      # label to silkscreen lines
EDGE_CLR = 0.6       # label to board edge
VIA_CLR = 0.05       # label to via (vias are tented, so this is for legibility)
NEAR = 4.0           # only obstacles this close to a part are considered


# --- geometry --------------------------------------------------------------------

def rotate(x, y, angle):
    """KiCad's convention: y down, positive angles counter-clockwise on screen."""
    r = math.radians(angle)
    return x * math.cos(r) + y * math.sin(r), -x * math.sin(r) + y * math.cos(r)


def bbox(points):
    xs, ys = zip(*points, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def overlaps(a, b, margin=0.0):
    return a[0] < b[2] + margin and b[0] < a[2] + margin and a[1] < b[3] + margin and b[1] < a[3] + margin


def gap(a, b):
    dx = max(b[0] - a[2], a[0] - b[2], 0)
    dy = max(b[1] - a[3], a[1] - b[3], 0)
    return math.hypot(dx, dy)


def inside(box, edge, margin):
    return box[0] > edge[0] + margin and box[1] > edge[1] + margin and box[2] < edge[2] - margin and box[3] < edge[3] - margin


def text_box(x, y, angle, text, size, thickness, justify=""):
    lines = text.split("\n")
    w = max(map(len, lines)) * size[0] * CHAR_W + thickness
    h = len(lines) * size[1] * 1.6 - size[1] * 0.6 + thickness
    if set(text) <= set("+-−=~·*"):   # symbols sit within the middle of the line
        h = size[1] * 0.7 + thickness
    x0 = {"left": 0.0, "right": -w}.get(justify, -w / 2)
    corners = [(x0, -h / 2), (x0 + w, -h / 2), (x0 + w, h / 2), (x0, h / 2)]
    return bbox([(x + cx, y + cy) for cx, cy in (rotate(cx, cy, angle) for cx, cy in corners)])


def segment_hits(box, seg, margin):
    (x0, y0), (x1, y1) = seg
    n = max(2, int(math.dist(seg[0], seg[1]) / 0.05))
    return any(box[0] - margin <= x0 + (x1 - x0) * i / n <= box[2] + margin
               and box[1] - margin <= y0 + (y1 - y0) * i / n <= box[3] + margin for i in range(n + 1))


def shape_segments(node, place):
    kind = node[0].removeprefix("fp_").removeprefix("gr_")
    if kind == "poly":
        p = [place(xy[1], xy[2]) for xy in children(child(node, "pts"), "xy")]
        return list(zip(p, p[1:] + p[:1], strict=True))
    if kind == "rect":
        s, e = child(node, "start"), child(node, "end")
        p = [place(s[1], s[2]), place(e[1], s[2]), place(e[1], e[2]), place(s[1], e[2])]
        return list(zip(p, p[1:] + p[:1], strict=True))
    if kind == "circle":
        c, e = child(node, "center"), child(node, "end")
        cx, cy = float(c[1]), float(c[2])
        r = math.dist((cx, cy), (float(e[1]), float(e[2])))
        p = [place(cx + r * math.cos(t * math.pi / 16), cy + r * math.sin(t * math.pi / 16)) for t in range(32)]
        return list(zip(p, p[1:] + p[:1], strict=True))
    p = [place(child(node, k)[1], child(node, k)[2]) for k in ("start", "mid", "end") if child(node, k)]
    return list(zip(p, p[1:], strict=False))


# --- board model -----------------------------------------------------------------

def font_of(node):
    font = child(child(node, "effects"), "font")
    size, th = child(font, "size"), child(font, "thickness")
    just = child(child(node, "effects"), "justify")
    return (float(size[1]), float(size[2])), float(th[1]) if th else 0.15, " ".join(just[1:]) if just else ""


def is_hidden(node):
    h = child(node, "hide")
    return h is not None and h[1:] in ([], ["yes"])


class Board:
    def __init__(self, path):
        self.path = Path(path)
        self.text = self.path.read_text(encoding="utf-8")
        tree = parse_sexpr(self.text)
        self.parts, self.texts, self.segments, self.vias = {}, [], [], []
        self.outlines = []   # footprint silkscreen only, without board graphics
        for n in children(tree, "footprint"):
            self._footprint(n)
        for g in tree[1:]:
            if not isinstance(g, list) or not g or child(g, "layer") is None:
                continue
            if g[0] == "gr_text" and child(g, "layer")[1] == "F.SilkS" and not is_hidden(g):
                at = child(g, "at")
                size, th, just = font_of(g)
                x, y, a = float(at[1]), float(at[2]), float(at[3]) if len(at) > 3 else 0.0
                self.texts.append(dict(text=g[1], box=text_box(x, y, a, g[1], size, th, just)))
            elif g[0] in ("gr_line", "gr_rect", "gr_poly", "gr_circle", "gr_arc") and child(g, "layer")[1] == "F.SilkS":
                self.segments += shape_segments(g, lambda x, y: (float(x), float(y)))
        self.vias = [(float(child(v, "at")[1]), float(child(v, "at")[2]), float(child(v, "size")[1]) / 2)
                     for v in children(tree, "via")]
        edges = [g for g in tree[1:] if isinstance(g, list) and g and g[0].startswith("gr_")
                 and child(g, "layer") is not None and child(g, "layer")[1] == "Edge.Cuts"]
        self.edge = bbox([pt for g in edges for pt in sum(shape_segments(g, lambda x, y: (float(x), float(y))), ())])

    def _footprint(self, n):
        at = child(n, "at")
        fx, fy, fr = float(at[1]), float(at[2]), float(at[3]) if len(at) > 3 else 0.0
        place = lambda x, y: (fx + rotate(float(x), float(y), fr)[0], fy + rotate(float(x), float(y), fr)[1])
        props = {p[1]: p for p in children(n, "property")}
        ref, value = props["Reference"][2], props["Value"][2] if "Value" in props else ""
        pads, courtyard = [], []
        for p in children(n, "pad"):
            pa, sz = child(p, "at"), child(p, "size")
            cx, cy = place(pa[1], pa[2])
            a = math.radians(float(pa[3]) if len(pa) > 3 else 0.0)
            w, h = float(sz[1]), float(sz[2])
            hw, hh = (w * abs(math.cos(a)) + h * abs(math.sin(a))) / 2, (w * abs(math.sin(a)) + h * abs(math.cos(a))) / 2
            if any("Cu" in str(l) for l in child(p, "layers")[1:]):
                pads.append((cx - hw, cy - hh, cx + hw, cy + hh))
        for g in n[1:]:
            if isinstance(g, list) and g and g[0].startswith("fp_") and child(g, "layer") is not None:
                layer = child(g, "layer")[1]
                if layer == "F.CrtYd":
                    courtyard += [pt for seg in shape_segments(g, place) for pt in seg]
                elif layer == "F.SilkS":
                    self.segments += shape_segments(g, place)
                    self.outlines += shape_segments(g, place)
        refp = props["Reference"]
        ra = child(refp, "at")
        size, th, just = font_of(refp)
        lx, ly = place(ra[1], ra[2])
        body = bbox(courtyard) if courtyard else (bbox([c for b in pads for c in (b[:2], b[2:])]) if pads else (fx, fy, fx, fy))
        self.parts[ref] = dict(ref=ref, value=value, lib=n[1], at=(fx, fy, fr), side=child(n, "layer")[1],
                               pads=pads, body=body, label=(lx, ly, float(ra[3]) if len(ra) > 3 else 0.0),
                               size=size, thickness=th, justify=just, hidden=is_hidden(refp),
                               label_layer=child(refp, "layer")[1])

    def label_box(self, ref, x=None, y=None, angle=None):
        p = self.parts[ref]
        lx, ly, la = p["label"]
        return text_box(lx if x is None else x, ly if y is None else y, la if angle is None else angle,
                        ref, p["size"], p["thickness"], p["justify"] if x is None else "")

    def front_labels(self, include_hidden=()):
        return sorted((r for r, p in self.parts.items() if p["label_layer"] == "F.SilkS" and p["side"] == "F.Cu"
                       and (not p["hidden"] or r in include_hidden) and not r.endswith("**")), key=natural)

    def write_labels(self, moves, show):
        """Rewrite Reference positions (board coordinates) and un-hide `show`."""
        blocks = re.split(r"(?m)^(?=\t\(footprint )", self.text)
        for i, block in enumerate(blocks):
            m = re.search(r'\(property "Reference" "([^"]+)"\n\t+\(at ([^)]*)\)', block)
            if not m or (m[1] not in moves and m[1] not in show):
                continue
            start, end = m.start(), block.index("\n\t\t)", m.start())
            prop = block[start:end]
            if m[1] in moves:
                x, y, angle = moves[m[1]]
                fx, fy, fr = self.parts[m[1]]["at"]
                lx, ly = rotate(x - fx, y - fy, -fr)
                prop = prop.replace(f"(at {m[2]})", f"(at {lx:.4g} {ly:.4g} {angle:g})", 1)
            if m[1] in show:
                prop = re.sub(r"\n\t+\(hide yes\)", "", prop, count=1)
            blocks[i] = block[:start] + prop + block[end:]
        self.path.write_text("".join(blocks), encoding="utf-8")


def natural(ref):
    m = re.fullmatch(r"(\D*)(\d*)(.*)", ref)
    return m[1], int(m[2] or 0), m[3]


# --- checking ----------------------------------------------------------------------

class Obstacles:
    """Everything a label near one part must stay clear of."""

    def __init__(self, board, around):
        self.board = board
        near = lambda box: gap(around, box) < NEAR
        self.pads = [b for p in board.parts.values() for b in p["pads"] if near(b)]
        self.bodies = {r: p["body"] for r, p in board.parts.items() if near(p["body"]) and not r.endswith("**")}
        self.texts = [t["box"] for t in board.texts if near(t["box"])]
        self.segments = [s for s in board.segments if near(bbox(list(s)))]
        self.outlines = [s for s in board.outlines if near(bbox(list(s)))]
        self.vias = [(x - r, y - r, x + r, y + r) for x, y, r in board.vias if near((x - r, y - r, x + r, y + r))]

    def problems(self, box, own=None, labels=(), vias=True, skip_text=None, free_text=False):
        """free_text: board text, judged by part outlines rather than courtyards."""
        out = []
        if not inside(box, self.board.edge, EDGE_CLR):
            out.append("off the board edge")
        if any(overlaps(box, b, PAD_CLR) for b in self.pads):
            out.append("on a pad")
        on = [] if free_text else [r for r, b in self.bodies.items() if r != own and overlaps(box, b, -0.02)]
        if on:
            out.append(f"on {', '.join(on)}")
        if own is not None and overlaps(box, self.bodies.get(own, (0, 0, 0, 0)), -0.02):
            out.append("on its own part")
        if any(overlaps(box, b, TEXT_CLR) for b in self.texts if b is not skip_text):
            out.append("on other text")
        if any(overlaps(box, b, TEXT_CLR) for r, b in labels if r != own):
            out.append("on another label")
        if any(segment_hits(box, s, 0.0 if free_text else SILK_CLR) for s in (self.outlines if free_text else self.segments)):
            out.append("on silkscreen lines")
        if vias and any(overlaps(box, b, VIA_CLR) for b in self.vias):
            out.append("on a via")
        return out


def ambiguity(box, own, bodies):
    mine = gap(box, bodies[own])
    others = min((gap(box, b) for r, b in bodies.items() if r != own), default=9.0)
    return mine, others


def check(board, keep=()):
    labels = [(r, board.label_box(r)) for r in board.front_labels()]
    issues = []
    for r, box in labels:
        if r in keep:
            continue
        obs = Obstacles(board, board.parts[r]["body"])
        found = [p for p in obs.problems(box, own=r, labels=labels, vias=False) if p != "on its own part"]
        mine, others = ambiguity(box, r, obs.bodies)
        if mine > 1.2:
            found.append(f"{mine:.1f} mm from its part")
        if others < mine - 0.05 and others < 0.8:
            found.append("closer to another part")
        if found:
            issues.append(f"{r}: {'; '.join(found)}")
    for t in board.texts:
        obs = Obstacles(board, t["box"])
        found = obs.problems(t["box"], labels=labels, vias=False, skip_text=t["box"], free_text=True)
        if found:
            issues.append(f"text {t['text']!r}: {'; '.join(found)}")
    return issues


# --- placing -----------------------------------------------------------------------

def candidates(board, ref):
    """Label positions around the part: four sides, several gaps and offsets, two angles."""
    p = board.parts[ref]
    b = p["body"]
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    for angle in (0.0, 90.0):
        t = text_box(0, 0, angle, ref, p["size"], p["thickness"])
        w, h = t[2] - t[0], t[3] - t[1]
        for g in (0.1, 0.35, 0.7, 1.1):
            for side in ("top", "bottom", "left", "right"):
                for shift in (-0.5, -0.25, 0.0, 0.25, 0.5):
                    if side in ("top", "bottom"):
                        x = cx + shift * abs(b[2] - b[0] - w)
                        y = b[1] - g - h / 2 if side == "top" else b[3] + g + h / 2
                    else:
                        y = cy + shift * abs(b[3] - b[1] - h)
                        x = b[0] - g - w / 2 if side == "left" else b[2] + g + w / 2
                    yield round(x, 3), round(y, 3), angle, side
    lx, ly, la = p["label"]
    yield lx, ly, la, "current"


def place(board, keep=(), show=()):
    todo = [r for r in board.front_labels(include_hidden=show) if r not in keep]
    fixed = [(r, board.label_box(r)) for r in board.front_labels() if r in keep]
    obstacles = {r: Obstacles(board, board.parts[r]["body"]) for r in todo}
    via_ok = set()

    def score(ref, cand, placed):
        x, y, angle, side = cand
        if side == "current":
            box = board.label_box(ref)
        else:
            box = board.label_box(ref, x, y, angle)
        obs = obstacles[ref]
        labels = fixed + [(r, b) for r, b in placed.items() if r != ref]
        if obs.problems(box, own=ref, labels=labels, vias=ref not in via_ok):
            return None
        mine, others = ambiguity(box, ref, obs.bodies)
        s = 3 * mine + 6 * max(0.0, mine + 0.7 - others) + (1.0 if angle % 180 else 0.0) + (0.3 if side in ("left", "right") else 0.0)
        return s - (0.4 if side == "current" else 0.0), box

    def options(ref, placed):
        return sorted(((res[0], c, res[1]) for c in candidates(board, ref) if (res := score(ref, c, placed))), key=lambda t: t[0])

    for ref in todo:   # a label with no via-free spot may cross a tented via
        if not options(ref, {}):
            via_ok.add(ref)
    placed = {r: board.label_box(r) for r in todo if not board.parts[r]["hidden"]}
    choice = {}
    for _ in range(4):
        for ref in sorted(todo, key=lambda r: len(options(r, placed))):
            opts = options(ref, placed)
            if opts:
                choice[ref] = opts[0][1]
                placed[ref] = opts[0][2]
            else:
                choice[ref] = None
                placed.pop(ref, None)

    # Equivalent parts (same footprint, value and orientation) take the majority side.
    groups = defaultdict(list)
    for ref in todo:
        if choice.get(ref):
            p = board.parts[ref]
            groups[(p["lib"], p["value"], p["at"][2] % 360)].append(ref)
    for members in groups.values():
        if len(members) < 2:
            continue
        for _ in range(2):
            styles = Counter((choice[r][3], choice[r][2]) for r in members if choice[r][3] != "current")
            for ref in members:
                opts = options(ref, placed)
                if not opts:
                    continue
                for style, _n in styles.most_common():
                    pick = next(((s, c, b) for s, c, b in opts if (c[3], c[2]) == style and s <= opts[0][0] + 1.5), None)
                    if pick:
                        choice[ref], placed[ref] = pick[1], pick[2]
                        break

    moves = {r: c[:3] for r, c in choice.items() if c and c[3] != "current"}
    unplaced = [r for r, c in choice.items() if c is None]
    return moves, unplaced, via_ok


# --- command line ------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["check", "place"])
    ap.add_argument("board", type=Path)
    ap.add_argument("--keep", nargs="*", default=[], help="labels to leave where they are")
    ap.add_argument("--show", nargs="*", default=[], help="hidden labels to show and place")
    ap.add_argument("--strict", action="store_true", help="check: exit 1 if anything is found")
    args = ap.parse_args()

    board = Board(args.board)
    if args.mode == "check":
        issues = check(board, keep=set(args.keep))
        for line in issues:
            print(f"labels: {line}")
        print(f"labels: {len(issues)} problem(s) in {len(board.front_labels())} reference labels and {len(board.texts)} texts")
        sys.exit(1 if issues and args.strict else 0)

    moved, show = set(), set(args.show)
    for _ in range(4):   # each pass frees or takes space the next one may use; stop when settled
        moves, unplaced, via_ok = place(board, keep=set(args.keep), show=show)
        if not moves and not show:
            break
        board.write_labels(moves, show=show)
        moved |= set(moves)
        board, show = Board(args.board), set()
    for ref in sorted(via_ok, key=natural):
        print(f"labels: {ref} has no spot clear of vias; it may cross a tented via")
    for ref in sorted(unplaced, key=natural):
        print(f"labels: {ref} has no clear spot; left where it was")
    print(f"labels: moved {len(moved)} label(s) in {args.board}")


if __name__ == "__main__":
    main()

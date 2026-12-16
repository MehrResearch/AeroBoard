#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Render the board in 3D with every part shown, including do-not-populate ones.

kicad-cli hides DNP footprints, which on AeroBoard includes the Pico, the coils and
the connectors. This renders a temporary copy with the DNP flags cleared. The copy
sits next to the real board so ${KIPRJMOD} 3D models and project text variables
resolve, and it is removed afterwards.

Usage: uv run --script tools/render.py [options] BOARD.kicad_pcb OUTPUT.png [-- KICAD_CLI_RENDER_OPTIONS]
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path


def clear_dnp(text):
    text = re.sub(r"(\(attr\b[^()]*?)\s+dnp\b", r"\1", text)  # (attr smd dnp) -> (attr smd)
    return re.sub(r"\s*\(dnp(?: yes)?\)", "", text)           # (dnp) / (dnp yes)


@contextmanager
def populated_copy(board):
    """A hidden sibling of `board` with every part populated, deleted on exit."""
    stem = board.with_name(f".render-{board.stem}-{os.getpid()}")
    copy = stem.with_suffix(".kicad_pcb")
    try:
        copy.write_text(clear_dnp(board.read_text(encoding="utf-8")), encoding="utf-8")
        if (pro := board.with_suffix(".kicad_pro")).exists():
            shutil.copy(pro, stem.with_suffix(".kicad_pro"))
        yield copy
    finally:
        for suffix in (".kicad_pcb", ".kicad_pro", ".kicad_prl"):
            stem.with_suffix(suffix).unlink(missing_ok=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--kicad-cli", default=os.environ.get("KICAD_CLI", "kicad-cli"))
    ap.add_argument("--size", type=int, default=1200, help="image width and height in pixels")
    ap.add_argument("--quality", default="high", choices=["basic", "high"])
    ap.add_argument("--side", default="top")
    ap.add_argument("extra", nargs="*", help="further kicad-cli render options, after --")
    args = ap.parse_args()

    output = args.output.resolve()
    with populated_copy(args.board.resolve()) as board:
        result = subprocess.run(
            [args.kicad_cli, "pcb", "render", "--quality", args.quality, "--side", args.side,
             "--width", str(args.size), "--height", str(args.size), "-o", output, *args.extra, board],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if result.returncode or not output.exists():
        sys.stderr.write(result.stdout)
        raise SystemExit("render.py: kicad-cli render failed")
    print(f"render: wrote {args.output}")


if __name__ == "__main__":
    main()

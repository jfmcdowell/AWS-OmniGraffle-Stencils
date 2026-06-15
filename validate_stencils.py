#!/usr/bin/env python3
from __future__ import annotations

import argparse
import gzip
import plistlib
import sys
from pathlib import Path


def validate(root: Path) -> list[str]:
    errors: list[str] = []
    stencils = sorted(root.rglob("*.gstencil"))
    if not stencils:
        return [f"no .gstencil files found under {root}"]

    for stencil in stencils:
        plist_path = stencil / "data.plist"
        if not plist_path.exists():
            errors.append(f"{stencil}: missing data.plist")
            continue
        try:
            plist = plistlib.loads(gzip.decompress(plist_path.read_bytes()))
        except Exception as exc:
            errors.append(f"{stencil}: cannot read data.plist: {exc}")
            continue
        try:
            graphics = plist["Sheets"][0]["GraphicsList"]
        except (KeyError, IndexError, TypeError):
            errors.append(f"{stencil}: missing Sheets[0].GraphicsList")
            continue
        if not graphics:
            errors.append(f"{stencil}: contains no shapes")

    return errors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    args = parser.parse_args()

    errors = validate(args.root)
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"stencil validation passed: {args.root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

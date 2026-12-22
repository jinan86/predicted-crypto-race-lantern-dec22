#!/usr/bin/env python3
"""Copy the predicted.gg bind receipt to the make.fun output directory.

The competition harness runs this entry point with MAKEFUN_BOT_DIR pointing
at the bot directory (default /bot) and MAKEFUN_OUTPUT_DIR pointing at the
output directory (default /output). PREDICTED.json is copied byte for byte
so the signed bind receipt is reproduced exactly. When MAKEFUN_BOT_DIR does
not contain the receipt, the directory containing this file is used instead,
which keeps local runs working from a plain checkout.
"""

import os
import shutil
import sys
from pathlib import Path


def find_receipt() -> Path:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    candidate = bot_dir / "PREDICTED.json"
    if candidate.is_file():
        return candidate
    fallback = Path(__file__).resolve().parent / "PREDICTED.json"
    if fallback.is_file():
        return fallback
    raise FileNotFoundError(
        "PREDICTED.json not found in MAKEFUN_BOT_DIR or beside main.py"
    )


def main() -> int:
    source = find_receipt()
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / "PREDICTED.json"
    if source.resolve() != destination.resolve():
        shutil.copyfile(source, destination)
    return 0


if __name__ == "__main__":
    sys.exit(main())

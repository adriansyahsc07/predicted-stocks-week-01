#!/usr/bin/env python3
"""Garuda Equities sandbox entrypoint (predicted-stocks-race-01).

The make.fun sandbox runs this file offline. Its single job is to hand the
grader the bind receipt: copy PREDICTED.json from the repository root into
the output directory, byte for byte. The live trading bot lives in
python/main.py and runs on the entrant's own machine; nothing here trades.
"""

import os
import shutil
import sys
from pathlib import Path


def repo_root() -> Path:
    """Where the submitted repository sits inside the sandbox."""
    env_dir = os.environ.get("MAKEFUN_BOT_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return Path(__file__).resolve().parent


def output_dir() -> Path:
    env_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "").strip()
    return Path(env_dir) if env_dir else Path("/output")


def find_receipt() -> Path:
    """Locate PREDICTED.json, tolerating a sandbox that mounts the repo
    somewhere other than MAKEFUN_BOT_DIR."""
    candidates = [repo_root() / "PREDICTED.json", Path.cwd() / "PREDICTED.json"]
    for cand in candidates:
        if cand.is_file():
            return cand
    return candidates[0]


def main() -> int:
    src = find_receipt()
    dst_dir = output_dir()
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / "PREDICTED.json"
    try:
        shutil.copyfile(src, dst)
    except OSError as exc:
        print(f"could not copy {src} to {dst}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

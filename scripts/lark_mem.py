#!/usr/bin/env python3
"""Thin CLI entrypoint for feishu-memory."""

import sys
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from feishu_memory.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python
"""Thin development wrapper for the devin-token-analytics CLI."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from devin_token_analytics.cli import main


if __name__ == "__main__":
    raise SystemExit(main())

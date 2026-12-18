"""Stands in for the iflh test runner's conftest, whose CONFIG is /config."""

from pathlib import Path

CONFIG = Path(__file__).resolve().parents[1]

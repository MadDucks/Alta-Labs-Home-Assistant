"""Pytest configuration for alta_control unit tests.

The repo is a flat DSH build: it IS the `alta_control` package, deployed by
copying the tree under custom_components/. Its parent dir goes on sys.path so
tests import it exactly as HA does (`alta_control.*`), matching the deployed
layout.
"""

from __future__ import annotations

import sys
from pathlib import Path

_pkg = Path(__file__).resolve().parent.parent.parent  # repo root == package dir
_parent = _pkg.parent

if str(_parent) not in sys.path:
    sys.path.insert(0, str(_parent))

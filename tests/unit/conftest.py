"""Pytest configuration: import the integration the way HA does.

The package lives at custom_components/alta_control/, so pointing sys.path
at the repo root is all the harness needs; pytest_homeassistant_custom_component
supplies the hass fixtures and MockConfigEntry helper.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

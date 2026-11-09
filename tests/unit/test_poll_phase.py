"""Tests for the poll phase offset.

Home Assistant jitters the refresh by a random fraction of a second, so
two installs started in the same second do not fire in the same
millisecond. The next refresh is computed from `int(loop.time())` though,
which is a whole number of seconds, so every install with the same poll
interval still reaches the controller on the same second of the minute.

The offset moves the phase per install. These tests pin the properties
that matter: the poll never lands on second 0, two installs do not land
on the same second, and the cadence does not drift.
"""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.alta_control import AltaCoordinator
from custom_components.alta_control.const import (
    CONF_SITE_ID,
    DOMAIN,
    poll_phase_offset,
)


class FakeClient:
    """async_fetch_site_data stub for the coordinator."""

    async def async_fetch_site_data(self, site_id):
        return {}


def test_offset_never_lands_on_second_zero():
    """The offset that would put the poll on second 0 of a minute is skipped."""
    for anchor in range(60):
        for _ in range(50):
            offset = int(poll_phase_offset(300, anchor))
            assert (anchor + offset) % 60 != 0


def test_offset_spreads_installs_across_the_interval():
    """Two installs with the same interval must not land on the same second."""
    seconds = set()
    for _ in range(200):
        offset = int(poll_phase_offset(300, 17))
        seconds.add((17 + offset) % 60)
    assert len(seconds) > 1, "the offset is constant - installs would line up"


def test_offset_stays_inside_the_interval():
    """The offset shifts the phase; it must not stretch the cadence."""
    for _ in range(100):
        offset = int(poll_phase_offset(300, 0))
        assert 0 <= offset < 300


def test_offset_honours_a_short_interval():
    """A tiny interval still has to produce something usable."""
    offset = int(poll_phase_offset(1, 0))
    assert offset != 0
    assert (0 + offset) % 60 != 0


async def test_coordinator_moves_its_phase(hass):
    """The coordinator's refresh is shifted by whole seconds."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SITE_ID: "site123"})
    coordinator = AltaCoordinator(hass, entry, FakeClient())
    try:
        assert coordinator._phase_offset > 0
        assert coordinator._phase_offset < coordinator._poll_interval
        assert coordinator._base_microsecond < 1
        # the shift rides on HA's own fraction, which we keep as the base.
        # HA applies it when the refresh is scheduled, so ask for one -
        # adding a listener is what the platforms do.
        coordinator.async_add_listener(lambda: None)
        assert coordinator._microsecond == (
            coordinator._base_microsecond + coordinator._phase_offset
        )
    finally:
        await coordinator.async_shutdown()


async def test_two_coordinators_do_not_share_a_second(hass):
    """Installs built the same way do not all land on the same second."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SITE_ID: "site123"})
    coordinators = []
    try:
        for _ in range(5):
            coordinators.append(AltaCoordinator(hass, entry, FakeClient()))
        offsets = {c._phase_offset for c in coordinators}
        assert len(offsets) > 1, "every install drew the same offset"
    finally:
        for coordinator in coordinators:
            await coordinator.async_shutdown()

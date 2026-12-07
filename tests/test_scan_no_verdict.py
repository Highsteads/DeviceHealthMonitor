#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_scan_no_verdict.py
# Description: 2.16.0. Two checks that answered "healthy" when they had no evidence.
#              The presence gate (F41) cleared a live alert on every outing, logged a
#              false recovery and paged again on return; and a frozen "away" hid the
#              device for good. A zigbee2mqtt device with no lastSeen and no
#              availability (F42, zigbee2mqtt's defaults) was never checked, and
#              nothing said so.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from conftest import FakeDevice

SHELLY_G1 = "com.clives.indigoplugin.shellyg1"
UNIFI     = "com.clives.indigoplugin.unifihealth"
Z2M       = "com.clives.indigoplugin.z2mbridge"
CAR, CLIVE, JANE = 7001, 7002, 7003


def car():
    return FakeDevice(CAR, "Qashqai Battery Monitor", SHELLY_G1, error_state="unreachable",
                      hours_since_comm=0.01, states={"onOffState": True})


def presence(dev_id, value, hours=0.01):
    return FakeDevice(dev_id, f"Presence {dev_id}", UNIFI, states={"presence": value},
                      hours_since_comm=hours)


def gate(plugin_mod, plugin, clive="away", jane="home", clive_hours=0.01):
    plugin.presence_gated_by_id = {CAR: [CLIVE, JANE]}
    plugin_mod.indigo.devices[CAR]   = car()
    plugin_mod.indigo.devices[CLIVE] = presence(CLIVE, clive, clive_hours)
    plugin_mod.indigo.devices[JANE]  = presence(JANE, jane)


# --------------------------------------------------------------------------
# F41
# --------------------------------------------------------------------------

def test_an_outing_does_not_clear_a_live_alert(plugin_mod, plugin, pushover):
    """Fails on 2.15.2: [RECOVERED] on the way out, a second page on the way back."""
    gate(plugin_mod, plugin, clive="home")
    plugin._run_scan()                                     # both home: reported
    assert CAR in plugin.alerted and len(pushover.sent) == 1
    plugin_mod.indigo.devices[CLIVE].states["presence"] = "away"
    plugin._run_scan()                                     # out in the car
    assert CAR in plugin.alerted, "held back is no verdict, not a recovery"
    plugin_mod.indigo.devices[CLIVE].states["presence"] = "home"
    plugin._run_scan()                                     # home again, still dead
    assert len(pushover.sent) == 1, "the same outage is not paged twice"
    assert not [m for m, _ in plugin_mod.indigo.server.lines if "[RECOVERED]" in m]


def test_a_frozen_away_reading_does_not_hold_the_gate(plugin_mod, plugin, pushover):
    """A presence device not written for hours is not evidence: alert as before."""
    gate(plugin_mod, plugin, clive="away", clive_hours=plugin_mod.Plugin.PRESENCE_MAX_AGE_HOURS + 1)
    offline, _ = plugin._check_device_health(car())
    assert offline is True


def test_a_fresh_away_reading_still_holds_the_gate(plugin_mod, plugin):
    gate(plugin_mod, plugin, clive="away", clive_hours=1)
    assert plugin._check_device_health(car()) == (None, None)


def test_a_presence_device_with_no_clock_does_not_hold_the_gate(plugin_mod, plugin):
    gate(plugin_mod, plugin, clive="away")
    plugin_mod.indigo.devices[CLIVE].lastSuccessfulComm = None
    plugin_mod.indigo.devices[CLIVE].lastChanged = None
    offline, _ = plugin._check_device_health(car())
    assert offline is True


# --------------------------------------------------------------------------
# F42
# --------------------------------------------------------------------------

def no_clock(dev_id=1, name="Hall Sensor", availability=None):
    states = {} if availability is None else {"availability": availability}
    return FakeDevice(dev_id, name, Z2M, states=states)       # no lastSeen, no comm


def warnings(indigo_mod):
    return [m for m, _ in indigo_mod.server.lines if "no last-seen time" in m]


def test_no_clock_and_no_availability_is_no_verdict(plugin):
    """Fails on 2.15.2: read as healthy, so it could never be reported."""
    assert plugin._check_z2m(no_clock(availability="")) == (None, None)
    assert plugin._check_z2m(no_clock()) == (None, None)


def test_no_clock_with_availability_online_is_healthy(plugin):
    assert plugin._check_z2m(no_clock(availability="online")) == (False, "")


def test_no_clock_with_availability_offline_is_still_reported(plugin):
    dev = no_clock(availability="offline")
    plugin._check_z2m(dev)                  # a mains device is asked once first
    offline, _ = plugin._check_z2m(dev)
    assert offline is True


def test_a_device_with_no_lastseen_is_named_once(plugin_mod, indigo_mod, plugin, pushover):
    indigo_mod.devices[1] = no_clock(1, "Hall Sensor", "")
    indigo_mod.devices[2] = no_clock(2, "Landing Lamp", "online")
    for _ in range(3):
        plugin._run_scan()
    got = warnings(indigo_mod)
    assert len(got) == 1
    assert "Two Zigbee devices have" in got[0]
    assert "Hall Sensor" in got[0] and "Landing Lamp" in got[0] and "last_seen" in got[0]


def test_a_device_that_loses_its_lastseen_again_is_named_again(plugin_mod, indigo_mod,
                                                               plugin, pushover):
    from datetime import datetime
    dev = no_clock(1, "Hall Sensor", "online")
    indigo_mod.devices[1] = dev
    plugin._run_scan()
    dev.states["lastSeen"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    plugin._run_scan()
    del dev.states["lastSeen"]
    plugin._run_scan()
    assert len(warnings(indigo_mod)) == 2
    assert "One Zigbee device has" in warnings(indigo_mod)[0]

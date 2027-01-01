"""The server end to end: a simulated relay, the driver, and an OPC UA client."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from asyncua import ua
from asyncua.ua import uaerrors
from conftest import Harness, eventually

from ion_opcua.history import History

pytestmark = pytest.mark.anyio

ON = ua.Variant(True, ua.VariantType.Boolean)
OFF = ua.Variant(False, ua.VariantType.Boolean)


def mode(name: str) -> ua.Variant:
    return ua.Variant(name, ua.VariantType.String)


async def groups(harness: Harness) -> list[str]:
    return sorted(name for name in await harness.children() if name.startswith("group"))


async def test_measurements_and_groups(start: Any) -> None:
    harness = await start()
    assert await harness.value("SerialNumber") == "SIM00001"
    assert await harness.value("FirmwareVersion") == "2.3.0"
    assert await harness.value("ControllerVersion") == "1.4.2"
    assert await harness.value("Stale") is False

    voltage = await harness.data("channel1.Voltage")
    assert voltage.StatusCode.is_good()
    assert 200 < voltage.Value.Value < 260
    assert voltage.Value.VariantType == ua.VariantType.Double
    units = await harness.node("channel1.Voltage").get_child("0:EngineeringUnits")
    assert (await units.read_value()).DisplayName.Text == "V"
    limits = await (await harness.node("channel1.Voltage").get_child("0:EURange")).read_value()
    assert (limits.Low, limits.High) == (0.0, 650.0)
    exported = await harness.value("channel2.ActivePower")
    assert exported < 0  # the simulator's channel2 is a generator
    assert 0 <= await harness.value("channel3.CurrentTHD") <= 100  # percent
    assert await harness.value("channel1.Group") == "group1"
    assert await harness.value("channel4.Group") == "group2"

    assert await groups(harness) == ["group1", "group2"]
    assert (await harness.node("group1").read_display_name()).Text == "group1 (channel1, channel2, channel3)"
    assert (await harness.node("group2").read_display_name()).Text == "group2 (channel4)"
    assert await harness.value("group1.Channels") == ["channel1", "channel2", "channel3"]
    assert await harness.value("group1.Mode") == "schedule"
    assert await harness.value("group1.ReportedMode") == "schedule"
    assert await harness.value("group1.ModeCause") == ""
    assert await harness.value("group1.PendingMode") == ""
    assert await harness.value("group1.Locked") is False
    assert await harness.value("group1.Switchable") is False
    assert sorted(await harness.children("group1")) == sorted([
        "Channels", "On", "Mode", "ReportedMode", "ModeCause", "PendingMode", "Locked", "Switchable",
        "SwitchGroup", "SetGroupMode", "ReleaseGroup",
    ])
    assert (await harness.client.nodes.server.read_display_name()).Text  # the server answers its own nodes
    names = await harness.client.get_namespace_array()
    assert "http://ionelectricity.com/UA/Circuits/" in names


async def test_channels_and_groups_are_named_by_id(start: Any) -> None:
    harness = await start()
    root = harness.node()
    assert (await root.read_browse_name()).Name == "Circuits"
    assert (await root.read_display_name()).Text == "iON Circuits"  # the configured name
    assert set(await harness.children()) == {
        "SerialNumber", "FirmwareVersion", "ControllerVersion", "Connected", "Stale", "ActivePower",
        "EnergyImported", "EnergyExported", "SwitchAllGroups", "SetAllGroupsMode",
        "channel1", "channel2", "channel3", "channel4", "group1", "group2",
    }
    for path in ("channel1", "channel4", "group2"):
        node = harness.node(path)
        assert node.nodeid == ua.NodeId(f"Circuits.{path}", harness.idx)
        assert (await node.read_browse_name()).Name == path
    assert (await harness.node("channel3").read_display_name()).Text == "channel3"
    # The values that name a channel or a group are ids: the browse names of their objects.
    group = await harness.value("channel4.Group")
    assert (await harness.node(group).read_browse_name()).Name == group == "group2"
    for channel in await harness.value("group1.Channels"):
        assert (await harness.node(channel).read_browse_name()).Name == channel
    assert await harness.node("channel1.Group").read_data_type_as_variant_type() == ua.VariantType.String
    assert await harness.node("group1.Channels").read_data_type_as_variant_type() == ua.VariantType.String
    # The numbered names of version 0.1 are gone, and a number is no argument for a switch.
    for old in ("Channel1.Voltage", "Group1.On"):
        with pytest.raises(uaerrors.BadNodeIdUnknown):
            await harness.value(old)
    with pytest.raises(uaerrors.BadNodeIdUnknown):
        await harness.client.get_node(ua.NodeId("SmartRelay.Group2.SwitchGroup", harness.idx)).read_browse_name()
    with pytest.raises(uaerrors.BadInvalidArgument):
        await harness.call("group2.SwitchGroup", ua.Variant(2, ua.VariantType.Int32))
    assert not [c for c in harness.device.state()["commands"] if c["method"] == "PATCH"]  # nothing was sent


async def test_a_group_on_its_schedule_takes_no_switch_command(start: Any) -> None:
    harness = await start()
    with pytest.raises(uaerrors.BadInvalidState):
        await harness.call("group1.SwitchGroup", OFF)
    assert harness.device.state()["on"][:3] == [True, True, True]  # nothing was sent

    await harness.call("group1.SetGroupMode", mode("manual_override"))
    assert await harness.value("group1.Mode") == "manual_override"  # shown as soon as the call returns
    assert await harness.value("group1.Switchable") is True

    await harness.call("group1.SwitchGroup", OFF)  # returns once the relay reports the group off
    assert await harness.value("group1.On") is False
    assert [await harness.value(f"{c}.RelayOn") for c in ("channel1", "channel2", "channel3")] == [False] * 3
    assert harness.device.state()["on"][:3] == [False, False, False]
    assert await harness.value("group2.On") is False  # the simulator's channel4 starts off

    await harness.call("group1.SetGroupMode", mode("Schedule"))  # any case
    assert await harness.value("group1.Mode") == "schedule"


async def test_a_locked_group_takes_only_its_release(start: Any) -> None:
    harness = await start()
    harness.device.control({"fault": {"2": "overvoltage"}})

    async def locked() -> bool:
        return bool(await harness.value("group2.Locked"))

    await eventually(locked)
    assert await harness.value("group2.ReportedMode") == "fault"
    assert await harness.value("group2.ModeCause") == "overvoltage"
    assert await harness.value("group2.Mode") == ""
    with pytest.raises(uaerrors.BadInvalidState):
        await harness.call("group2.SwitchGroup", ON)
    with pytest.raises(uaerrors.BadInvalidState):
        await harness.call("group2.SetGroupMode", mode("schedule"))
    with pytest.raises(uaerrors.BadInvalidState):  # manual override releases a lock only through ReleaseGroup
        await harness.call("group2.SetGroupMode", mode("manual_override"))
    with pytest.raises(uaerrors.BadInvalidState):  # so taking control of every group leaves the lock alone
        await harness.call("SetAllGroupsMode", mode("manual_override"))
    assert await harness.value("group2.Locked") is True
    assert await harness.value("group1.Mode") == "schedule"  # all or nothing

    await harness.call("group2.ReleaseGroup")
    assert await harness.value("group2.Locked") is False
    assert await harness.value("group2.Mode") == "manual_override"
    await harness.call("group2.SwitchGroup", ON)
    assert await harness.value("group2.On") is True
    assert harness.device.state()["on"][3] is True


async def test_a_group_switched_on_the_panel(start: Any) -> None:
    harness = await start()
    harness.device.control({"local_control": {"1": False}})

    async def switched_off_by_hand() -> bool:
        return await harness.value("group1.ReportedMode") == "local_control" and not await harness.value("group1.On")

    await eventually(switched_off_by_hand)
    assert await harness.value("group1.Locked") is True
    await harness.call("group1.ReleaseGroup")
    assert await harness.value("group1.Mode") == "manual_override"
    assert await harness.value("group1.On") is False  # the relays stay as the panel left them


async def test_releasing_a_group_that_is_not_locked(start: Any) -> None:
    harness = await start()
    await harness.call("group1.ReleaseGroup")  # nothing to release
    assert await harness.value("group1.Mode") == "schedule"  # still on its schedule
    assert not [c for c in harness.device.state()["commands"] if c["method"] == "PATCH"]


async def test_demand_management(start: Any) -> None:
    harness = await start()
    harness.device.control({"chip_mode": {"2": "managed_demandcontrol"}})

    async def managed() -> bool:
        return await harness.value("group2.ModeCause") == "demandcontrol"

    await eventually(managed)
    assert await harness.value("group2.Mode") == "managed"
    assert await harness.value("group2.ReportedMode") == "managed"
    assert await harness.value("group2.Switchable") is False
    with pytest.raises(uaerrors.BadInvalidState):
        await harness.call("group2.SwitchGroup", ON)


async def test_other_requests_are_answered_during_a_call(start: Any) -> None:
    harness = await start()
    await harness.call("group1.SetGroupMode", mode("manual_override"))
    switch = asyncio.ensure_future(harness.call("group1.SwitchGroup", OFF))  # waits 3 s after the mode change
    await asyncio.sleep(0.5)
    began = time.monotonic()
    assert await harness.value("group1.Mode") == "manual_override"
    assert time.monotonic() - began < 1.0
    assert not switch.done()
    await switch
    assert await harness.value("group1.On") is False


async def test_every_group_at_once(start: Any) -> None:
    harness = await start()
    with pytest.raises(uaerrors.BadInvalidState):  # both groups are on their schedule
        await harness.call("SwitchAllGroups", ON)
    await harness.call("SetAllGroupsMode", mode("manual-override"))
    assert [await harness.value(f"{g}.Mode") for g in ("group1", "group2")] == ["manual_override"] * 2
    await harness.call("SwitchAllGroups", ON)
    assert [await harness.value(f"{g}.On") for g in ("group1", "group2")] == [True, True]
    assert harness.device.state()["on"] == [True, True, True, True]
    await harness.call("SwitchAllGroups", OFF)
    assert harness.device.state()["on"] == [False, False, False, False]


async def test_wrong_arguments(start: Any) -> None:
    harness = await start()
    with pytest.raises(uaerrors.BadInvalidArgument):
        await harness.call("group1.SetGroupMode", mode("fault"))  # the relay only reports it
    with pytest.raises(uaerrors.BadInvalidArgument):
        await harness.call("group1.SetGroupMode", ua.Variant(2, ua.VariantType.Int32))
    with pytest.raises(uaerrors.BadArgumentsMissing):
        await harness.call("group1.SwitchGroup")
    with pytest.raises(uaerrors.BadTooManyArguments):
        await harness.call("group1.SwitchGroup", ON, ON)
    with pytest.raises(uaerrors.BadInvalidArgument):
        await harness.call("SwitchAllGroups", ua.Variant("on", ua.VariantType.String))


async def test_a_command_that_the_relay_does_not_carry_out(start: Any) -> None:
    harness = await start(command_timeout=1.5)
    await harness.call("group1.SetGroupMode", mode("manual_override"))
    harness.device.control({"stuck": [1]})
    with pytest.raises(uaerrors.BadTimeout):
        await harness.call("group1.SwitchGroup", OFF)


class Events:
    def __init__(self) -> None:
        self.received: list[Any] = []

    def event_notification(self, event: Any) -> None:
        self.received.append(event)


async def event_types(harness: Harness) -> list[ua.NodeId]:
    return [ua.NodeId(name, harness.idx) for name in ("PowerQualityEventType", "RelayChangedEventType",
                                                       "DeviceEventType")]


async def history(harness: Harness) -> list[Any]:
    return await harness.node().read_event_history(None, None, 0, await event_types(harness))


async def test_events_live_and_in_history(start: Any, tmp_path: Path) -> None:
    harness = await start()
    types = await event_types(harness)
    on_relay, on_server = Events(), Events()
    relay_subscription = await harness.client.create_subscription(50, on_relay)
    await relay_subscription.subscribe_events(harness.node(), types)
    server_subscription = await harness.client.create_subscription(50, on_server)
    await server_subscription.subscribe_events(harness.client.nodes.server, types)

    async def device_events() -> list[Any]:
        return [e for e in await history(harness) if getattr(e, "Kind", None) in ("power_up", "clock_synchronized")]

    booted = await eventually(device_events)  # the simulator logs both when it starts
    assert sorted(e.Message.Text for e in booted) == ["The relay powered up", "The relay's clock was synchronised"]
    assert all(e.SourceName == "Circuits" and e.Severity in (300, 500) for e in booted)

    harness.device.control({"pq_event": {"channel": 2, "type": "DIP", "duration": 120, "value": 196.0, "dvss": 4.0}})

    async def dips() -> list[Any]:
        return [e for e in await history(harness) if getattr(e, "Kind", None) == "dip"]

    dip = (await eventually(dips))[0]
    assert dip.Channel == "channel2"
    assert dip.DurationMs == 120
    assert dip.Voltage == pytest.approx(196.0)
    assert dip.SteadyStateChange == pytest.approx(4.0)
    assert dip.SourceName == "channel2"
    assert dip.SourceNode == ua.NodeId("Circuits.channel2", harness.idx)
    assert dip.Message.Text == "Voltage dip on channel2: 196 V for 0.12 s"
    assert dip.Severity == 700
    assert dip.StartTime < dip.Time
    assert dip.RecordIndex == 0

    await harness.call("group1.SetGroupMode", mode("manual_override"))
    await harness.call("group1.SwitchGroup", OFF)

    async def switched() -> list[Any]:
        return [e for e in await history(harness) if getattr(e, "ChannelsOnAfter", None) == []]

    change = (await eventually(switched))[0]
    assert change.ChannelsOnBefore == ["channel1", "channel2", "channel3"]  # channel4 starts off
    assert change.Message.Text == "channel1, channel2 and channel3 switched off"
    assert change.SourceName == "Circuits"

    wanted = {"Voltage dip on channel2: 196 V for 0.12 s", "channel1, channel2 and channel3 switched off"}

    async def live() -> bool:  # the power-up came before the subscriptions, the dip and the switch after
        return all(wanted <= {e.Message.Text for e in events.received} for events in (on_relay, on_server))

    await eventually(live)
    await asyncio.sleep(3.5)  # one more check for events: nothing comes twice
    for events in (on_relay, on_server):
        messages = [e.Message.Text for e in events.received]
        assert all(messages.count(text) == 1 for text in wanted)
    state = json.loads((tmp_path / "sync_state.json").read_text(encoding="utf-8"))
    assert state == {"events_idx": change.RecordIndex + 1, "evepqi_idx": dip.RecordIndex + 1}


async def test_a_restart_carries_on_where_it_stopped(start: Any, tmp_path: Path) -> None:
    harness = await start()

    async def three() -> list[Any]:  # power-up, clock and the switch below
        events = await history(harness)
        return events if len(events) >= 3 else []

    await harness.call("group1.SetGroupMode", mode("manual_override"))
    await harness.call("group1.SwitchGroup", OFF)
    before = await eventually(three)
    voltages = await harness.node("channel1.Voltage").read_raw_history()
    assert voltages

    await harness.restart()
    harness.device.control({"pq_event": {"channel": 1, "type": "SWELL", "duration": 40, "value": 262.0}})

    async def four() -> list[Any]:
        events = await history(harness)
        return events if len(events) >= 4 else []

    after = await eventually(four)
    assert len(after) == len(before) + 1  # nothing was copied twice
    assert after[0].Message.Text == "Voltage swell on channel1: 262 V for 0.04 s"  # newest first
    assert len(await harness.node("channel1.Voltage").read_raw_history()) >= len(voltages)


async def test_an_earlier_state_file_is_carried_on(start: Any, tmp_path: Path, ion_sim: Any) -> None:
    device = ion_sim.RelayDevice(groups=[1, 1, 1, 2], apply_delay=0.2, refresh=0.5)
    device.control({"pq_event": [{"channel": 1, "type": "DIP"}, {"channel": 3, "type": "SWELL", "value": 255.0}]})
    # The old driver wrote the same keys: it had copied both system events and the first power-quality event.
    (tmp_path / "sync_state.json").write_text('{"evepqi_idx": 1, "events_idx": 2}', encoding="utf-8")
    harness = await start(device)

    async def swells() -> list[Any]:
        return [e for e in await history(harness) if getattr(e, "Kind", None) == "swell"]

    await eventually(swells)
    assert [e.Kind for e in await history(harness)] == ["swell"]


async def test_regrouping(start: Any) -> None:
    harness = await start()
    harness.device.control({"groups": [1, 2, 3, 4]})

    async def four_groups() -> bool:
        return await groups(harness) == ["group1", "group2", "group3", "group4"]

    await eventually(four_groups)
    assert (await harness.node("group1").read_display_name()).Text == "group1 (channel1)"
    assert await harness.value("group1.Channels") == ["channel1"]
    assert await harness.value("group3.Channels") == ["channel3"]
    assert await harness.value("channel2.Group") == "group2"

    changes = Changes()
    subscription = await harness.client.create_subscription(50, changes)
    await subscription.subscribe_data_change(harness.node("group2.On"))
    harness.device.control({"groups": [1, 1, 1, 1]})

    async def one_group() -> bool:
        return await groups(harness) == ["group1"]

    await eventually(one_group)
    assert await harness.value("group1.Channels") == ["channel1", "channel2", "channel3", "channel4"]
    assert await harness.value("channel4.Group") == "group1"
    assert (await harness.node("group1").read_display_name()).Text == (
        "group1 (channel1, channel2, channel3, channel4)"
    )

    async def told() -> bool:  # a client that monitored group2 learns that it went
        return ua.StatusCodes.BadNodeIdUnknown in changes.statuses

    await eventually(told)
    await harness.call("group1.SetGroupMode", mode("manual_override"))  # the group's methods still work
    await harness.call("group1.SwitchGroup", ON)
    assert harness.device.state()["on"] == [True, True, True, True]

    harness.device.control({"groups": [1, 1, 1, 2]})  # and back: group2 comes again, with its methods

    async def two_groups() -> bool:
        return await groups(harness) == ["group1", "group2"]

    await eventually(two_groups)
    assert await harness.value("group2.Channels") == ["channel4"]
    assert (await harness.data("group2.On")).StatusCode.is_good()
    await harness.call("group2.SetGroupMode", mode("schedule"))
    assert await harness.value("group2.Mode") == "schedule"


class Changes:
    def __init__(self) -> None:
        self.statuses: list[int] = []

    def datachange_notification(self, node: Any, value: Any, data: Any) -> None:
        self.statuses.append(data.monitored_item.Value.StatusCode.value)


async def test_a_group_comes_with_its_values(start: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    harness = await start()
    prepare = History.new_historized_node

    async def slowly(self: History, *arguments: Any) -> None:  # as on a slow SD card
        await asyncio.sleep(0.3)
        await prepare(self, *arguments)

    # While the history file makes a new group's tables, the server answers clients.
    monkeypatch.setattr(History, "new_historized_node", slowly)
    harness.device.control({"groups": [1, 2, 3, 4]})

    async def appeared() -> bool:
        return "group3" in await groups(harness)

    await eventually(appeared)
    assert await harness.value("group3.Channels") == ["channel3"]  # not BadWaitingForInitialData
    assert (await harness.data("group3.On")).StatusCode.is_good()

    async def kept() -> list[Any]:  # and the history has the group's values from the start
        return await harness.node("group3.On").read_raw_history()

    assert all(value.StatusCode.is_good() for value in await eventually(kept))


async def test_the_relay_goes_away(start: Any) -> None:
    harness = await start()
    harness.device.control({"drop": 1_000_000})  # the relay hangs up on every request

    async def offline() -> bool:
        return not await harness.connected()

    await eventually(offline)
    voltage = await harness.data("channel1.Voltage")
    assert voltage.StatusCode.value == ua.StatusCodes.BadCommunicationError
    assert voltage.Value.Value is None  # OPC UA: a value with a bad status code is null
    on = await harness.data("group1.On")
    assert on.StatusCode.value == ua.StatusCodes.BadCommunicationError
    with pytest.raises(uaerrors.BadCommunicationError):
        await harness.call("group1.SetGroupMode", mode("manual_override"))

    harness.device.control({"drop": 0})  # back
    await eventually(harness.connected)
    assert (await harness.data("channel1.Voltage")).StatusCode.is_good()
    assert (await harness.data("group1.On")).StatusCode.is_good()


async def test_a_relay_that_never_answered(start: Any, ion_sim: Any, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="ion_opcua.driver")
    harness = await start(ion_sim.RelayDevice(), wait=False, port=1)  # nothing listens on port 1

    async def failed() -> bool:
        return "Can't read the relay at 127.0.0.1" in caplog.text

    await eventually(failed)
    voltage = await harness.data("channel1.Voltage")
    assert voltage.StatusCode.value == ua.StatusCodes.BadWaitingForInitialData
    assert await groups(harness) == []
    assert await harness.value("Connected") is False


async def test_https_with_passcode_and_client_certificate(start: Any, ion_sim: Any, certs: Path) -> None:
    device = ion_sim.RelayDevice(groups=[1, 1, 1, 2], passcode="01234567", apply_delay=0.2)
    tls = ion_sim.tls_context(str(certs / "server.pem"), str(certs / "server.key"), str(certs / "ca.pem"))
    harness = await start(
        device, tls=tls, https=True, passcode="01234567", ca_cert=str(certs / "ca.pem"),
        client_cert=str(certs / "client.pem"), client_key=str(certs / "client.key"),
    )
    assert await harness.value("SerialNumber") == "SIM00001"
    await harness.call("group2.SetGroupMode", mode("manual_override"))
    await harness.call("group2.SwitchGroup", ON)
    assert harness.device.state()["on"][3] is True


async def test_a_wrong_passcode(start: Any, ion_sim: Any, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="ion_opcua.driver")
    harness = await start(ion_sim.RelayDevice(passcode="01234567"), wait=False, passcode="76543210")

    async def refused() -> bool:
        return any(r.levelno == logging.ERROR and "Can't read the relay" in r.getMessage() for r in caplog.records)

    await eventually(refused)
    assert await harness.value("Connected") is False
    with pytest.raises(uaerrors.BadCommunicationError):
        await harness.call("SetAllGroupsMode", mode("schedule"))


async def test_start_up_errors(tmp_path: Path) -> None:
    from conftest import make_config

    from ion_opcua.driver import Driver

    config = make_config(tmp_path, 1)
    first = Driver(config)
    await first.start()
    try:
        with pytest.raises(OSError):  # the endpoint's port is taken
            await Driver(config).start()
    finally:
        await first.stop()
    missing = replace(config, server=replace(config.server, history_file=str(tmp_path / "nowhere" / "history.db")))
    with pytest.raises(OSError, match="Can't open the history file"):
        await Driver(missing).start()


async def test_read_only(start: Any) -> None:
    harness = await start(server={"read_only": True})
    assert "SwitchAllGroups" not in await harness.children()
    assert "SwitchGroup" not in await harness.children("group1")
    assert await harness.value("group1.Mode") == "schedule"

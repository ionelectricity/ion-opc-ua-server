"""How ion-lan's values and errors become OPC UA values, messages and status codes."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from asyncua import ua
from ion_lan import (
    AuthenticationError,
    Channel,
    ChannelError,
    CommandTimeoutError,
    DeviceBusyError,
    DeviceConnectionError,
    DeviceError,
    DeviceEvent,
    DeviceEventKind,
    DeviceNotReadyError,
    Group,
    GroupError,
    NoDataError,
    NotSupportedError,
    PowerQualityEvent,
    PowerQualityKind,
    RelayChange,
    RelayChanged,
    RelayGroup,
    RelayLockedError,
    RelayMode,
    RelayModeError,
    TLSError,
)

from ion_opcua.__main__ import main
from ion_opcua.config import ServerConfig
from ion_opcua.server import (
    CHANNEL_MEASUREMENTS,
    VOLT,
    WATT_HOUR,
    RelayServer,
    channels_on,
    device_message,
    group_title,
    parse_mode,
    power_quality_message,
    relay_changed_message,
    selected_mode,
    status_for,
)

WHEN = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("text", "mode"),
    [
        ("schedule", RelayMode.SCHEDULE),
        ("SCHEDULE", RelayMode.SCHEDULE),
        ("manual_override", RelayMode.MANUAL_OVERRIDE),
        ("ManualOverride", RelayMode.MANUAL_OVERRIDE),
        ("manual override", RelayMode.MANUAL_OVERRIDE),
        ("manual-override", RelayMode.MANUAL_OVERRIDE),
        (" managed ", RelayMode.MANAGED),
        ("fault", None),
        ("local_control", None),
        ("schedule_override", None),
        ("", None),
        ("unlock", None),
    ],
)
def test_parse_mode(text: str, mode: RelayMode | None) -> None:
    assert parse_mode(text) is mode


def group(mode: RelayMode, cause: str | None = None) -> RelayGroup:
    return RelayGroup(
        group="group1", channels=("channel1", "channel2"), on=True, pending=None, mode=mode, mode_cause=cause,
        mode_pending=None,
    )


@pytest.mark.parametrize(
    ("mode", "shown"),
    [
        (RelayMode.SCHEDULE, "schedule"),
        (RelayMode.SCHEDULE_OVERRIDE, "schedule"),
        (RelayMode.MANUAL_OVERRIDE, "manual_override"),
        (RelayMode.MANAGED, "managed"),
        (RelayMode.TIMETABLE, ""),
        (RelayMode.LOCAL_CONTROL, ""),
        (RelayMode.FAULT, ""),
        (RelayMode.UNKNOWN, ""),
    ],
)
def test_selected_mode(mode: RelayMode, shown: str) -> None:
    assert selected_mode(group(mode)) == shown


def test_group_title() -> None:
    channels = (Channel.CHANNEL1, Channel.CHANNEL2, Channel.CHANNEL3)
    assert group_title(Group.GROUP1, channels) == "group1 (channel1, channel2, channel3)"
    assert group_title(Group.GROUP4, (Channel.CHANNEL4,)) == "group4 (channel4)"


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (RelayModeError("schedule", ("group1",)), ua.StatusCodes.BadInvalidState),
        (RelayLockedError("locked", ("group2",)), ua.StatusCodes.BadInvalidState),
        (GroupError("group3 has no channels"), ua.StatusCodes.BadNotFound),
        (CommandTimeoutError("late", ("group1",)), ua.StatusCodes.BadTimeout),
        (DeviceBusyError("busy"), ua.StatusCodes.BadResourceUnavailable),
        (DeviceNotReadyError("starting"), ua.StatusCodes.BadResourceUnavailable),
        (DeviceConnectionError("gone"), ua.StatusCodes.BadCommunicationError),
        (TLSError("untrusted"), ua.StatusCodes.BadCommunicationError),
        (AuthenticationError("passcode"), ua.StatusCodes.BadCommunicationError),
        (NoDataError("nothing yet"), ua.StatusCodes.BadNoData),
        (NotSupportedError("later"), ua.StatusCodes.BadNotSupported),
        (ValueError("mode"), ua.StatusCodes.BadInvalidArgument),
        (ChannelError("channel5"), ua.StatusCodes.BadInvalidArgument),
        (DeviceError("odd answer"), ua.StatusCodes.BadDeviceFailure),
        (RuntimeError("bug"), ua.StatusCodes.BadInternalError),
    ],
)
def test_status_for(error: Exception, status: int) -> None:
    assert status_for(error) == status


def pq(kind: PowerQualityKind, raw: str, voltage: float, duration: float) -> PowerQualityEvent:
    return PowerQualityEvent(
        index=3, time=WHEN, start=WHEN - timedelta(seconds=duration), channel="channel2", kind=kind, raw_type=raw,
        duration=duration, voltage=voltage, steady_state_change=1.5,
    )


def test_power_quality_messages() -> None:
    assert power_quality_message(pq(PowerQualityKind.DIP, "DIP", 196.0, 0.12)) == (
        "Voltage dip on channel2: 196 V for 0.12 s"
    )
    assert power_quality_message(pq(PowerQualityKind.SWELL, "SWELL", 262.5, 0.04)) == (
        "Voltage swell on channel2: 262.5 V for 0.04 s"
    )
    assert power_quality_message(pq(PowerQualityKind.INTERRUPTION, "INTERRUPT", 0.0, 125.0)) == (
        "Interruption on channel2 for 125 s"
    )
    assert power_quality_message(pq(PowerQualityKind.OTHER, "XYZ", 230.0, 1.5)) == (
        "Voltage event XYZ on channel2: 230 V for 1.5 s"
    )


def changed(*changes: tuple[str, bool]) -> RelayChanged:
    before = {"channel1": True, "channel2": True, "channel3": False, "channel4": False}
    after = dict(before)
    for channel, on in changes:
        after[channel] = on
    return RelayChanged(
        index=7, time=WHEN, before=before, after=after,
        changes=tuple(RelayChange(channel=c, on=on) for c, on in changes),
    )


def test_relay_changed_messages() -> None:
    assert relay_changed_message(changed(("channel3", True))) == "channel3 switched on"
    assert relay_changed_message(changed(("channel1", False), ("channel2", False))) == (
        "channel1 and channel2 switched off"
    )
    assert relay_changed_message(changed(("channel3", True), ("channel1", False))) == (
        "channel3 switched on; channel1 switched off"
    )
    assert relay_changed_message(changed()) == "The relay logged its relays' states; none switched"


def test_the_channels_on_before_and_after_a_change() -> None:
    event = changed(("channel3", True), ("channel1", False))
    assert channels_on(event.before) == ["channel1", "channel2"]  # by id, not four booleans
    assert channels_on(event.after) == ["channel2", "channel3"]
    assert all(type(channel) is str for channel in channels_on(event.after))  # plain strings for OPC UA
    assert channels_on(changed(("channel1", False), ("channel2", False)).after) == []


def test_device_messages() -> None:
    def event(kind: DeviceEventKind, raw: str) -> DeviceEvent:
        return DeviceEvent(index=1, time=WHEN, kind=kind, raw_type=raw, clock_before=None, clock_after=WHEN)

    assert device_message(event(DeviceEventKind.POWER_UP, "POWERUP")) == "The relay powered up"
    assert device_message(event(DeviceEventKind.CLOCK_CHANGED, "TIMECHANGED")) == "The relay's clock was set"
    assert device_message(event(DeviceEventKind.CLOCK_SYNCHRONIZED, "SYNC")) == "The relay's clock was synchronised"
    assert device_message(event(DeviceEventKind.OTHER, "REBOOT")) == "Device event REBOOT"


def test_units_are_unece_codes() -> None:
    assert VOLT.UnitId == 5655636  # "VLT"
    assert WATT_HOUR.UnitId == 5720146  # "WHR"
    assert {m.name for m in CHANNEL_MEASUREMENTS} >= {"Voltage", "Current", "ActivePower", "Frequency"}


def test_a_relay_clock_that_is_wrong(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="ion_opcua.server")
    server = RelayServer(ServerConfig(history_file=str(tmp_path / "history.db")), None)
    recent = WHEN - timedelta(seconds=40)  # a stale reading keeps its own time
    assert server._source_time(recent, WHEN) == recent
    assert server._source_time(datetime(2000, 1, 1, tzinfo=timezone.utc), WHEN) == WHEN  # a clock never set
    assert "The relay's clock says 2000-01-01 00:00:00 UTC" in caplog.text
    assert server._source_time(WHEN + timedelta(hours=1), WHEN) == WHEN
    assert server._source_time(WHEN, WHEN) == WHEN
    assert "The relay's clock is right again." in caplog.text


class FakeRelay:
    """What _release() and _set_mode() ask of ion-lan's AsyncSmartRelay."""

    def __init__(self, *groups: RelayGroup) -> None:
        self.groups = {g.group: g for g in groups}
        self.calls: list[tuple[object, ...]] = []

    async def read_groups(self) -> dict[Group, RelayGroup]:
        return self.groups

    async def read(self) -> str:
        self.calls.append(("read",))
        return "reading"

    async def set_mode(self, mode: RelayMode, *groups: Group, timeout: float) -> str:
        self.calls.append(("set_mode", mode, groups))
        return "reading"


def test_release_and_the_lock_rule_name_groups_by_id(tmp_path: Path) -> None:
    free = RelayGroup(
        group="group1", channels=("channel1", "channel2"), on=True, pending=None, mode=RelayMode.SCHEDULE,
        mode_cause=None, mode_pending=None,
    )
    tripped = RelayGroup(
        group="group2", channels=("channel3", "channel4"), on=False, pending=None, mode=RelayMode.FAULT,
        mode_cause="overvoltage", mode_pending=None,
    )
    relay = FakeRelay(free, tripped)
    server = RelayServer(ServerConfig(history_file=str(tmp_path / "history.db")), relay)  # type: ignore[arg-type]

    async def main() -> None:
        await server._release(Group.GROUP1)  # not locked: nothing to release
        await server._release(Group.GROUP2)
        with pytest.raises(GroupError) as gone:  # an installer regrouped the channels meanwhile
            await server._release(Group.GROUP3)
        assert str(gone.value) == "group3 has no channels, so it doesn't exist. The relay's groups: group1, group2."
        with pytest.raises(RelayLockedError) as caught:  # every group to manual override leaves a lock alone
            await server._set_mode(None, "manual_override")
        assert str(caught.value) == "Locked: group2 (fault). ReleaseGroup releases a locked group."
        assert caught.value.groups == (Group.GROUP2,)
        await server._set_mode(Group.GROUP1, "manual_override")  # group1 isn't locked

    asyncio.run(main())
    assert relay.calls == [
        ("read",),
        ("set_mode", RelayMode.MANUAL_OVERRIDE, (Group.GROUP2,)),
        ("set_mode", RelayMode.MANUAL_OVERRIDE, (Group.GROUP1,)),
    ]


def test_the_command_line_explains_a_bad_configuration(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(tmp_path / "nothing.ini")]) == 2
    assert "Can't read" in capsys.readouterr().err

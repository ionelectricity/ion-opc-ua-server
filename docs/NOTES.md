# Notes: version 0.2 (December 2026)

Work notes of the December marathon, unit `open-github-issues/integration-ion-opc-ua-server` (kiro-web sampaio96 "December marathon 89539e64 sub-agent opc-ua"), branch `marathon/integration-ion-opc-ua-server`. The user-facing description is the [README](../README.md), whose "Changes in version 0.2" lists every change, old and new.

## What changed

- **ion-lan 0.3.0** from [ion-lan-python](https://github.com/ionelectricity/ion-lan-python), `ion-lan>=0.3,<0.4`. The archived ion-lan repository was split on 2026-12-29. 0.3.0 is [ion-lan-python#2](https://github.com/ionelectricity/ion-lan-python/pull/2), not merged yet. It names channels and relay groups by id ([ion-lan#7](https://github.com/ionelectricity/ion-lan/issues/7)), and its collections are mappings keyed by id: the server loops over `.values()`, and reads `RelayChanged.before` and `.after` by id, where `list(event.before)` would now give the ids.
- **Ids in the address space.** The channel and group objects are `channel1` to `channel4` and `group1` to `group4`: browse names, node IDs and display names. A channel's `Group` and a group's `Channels` hold ids (String and String[]), and so does the power-quality event's `Channel`. The relay-change event's `Before` and `After`, four booleans by position, became `ChannelsOnBefore` and `ChannelsOnAfter`, the ids of the channels whose relays were on. Event messages and log lines name ids. No method takes a channel or a group as an argument, since each group's methods are on its object, so the methods are unchanged.
- **Names.** What said SmartRelay says Circuits: the root object `Circuits`, the namespace URI `http://ionelectricity.com/UA/Circuits/`, `CircuitsEventType`, and the defaults of `name` (`iON Circuits`) and `history_file` (`circuits_history.db`). The distribution, module and command keep their neutral names, `ion-opcua` and `ion_opcua`. The README, `config.example.ini`, the package description and the docstrings say iON Circuits (the iON 4-Circuit Smart Relay), and "circuit" no longer stands for a channel. The README no longer says that the repository will be renamed: it is `ion-opc-ua-server`.
- **Version 0.2.0.**
- **Tests.** The simulator fallback looks in ion-lan-python's submodule: `Path(ion_lan.__file__).parents[2] / "ion-lan-simulator" / "simulator"`, for `<ion-lan-python>/src/ion_lan/__init__.py`. `ION_LAN_SIMULATOR` works as before. New tests check the ids and names of the address space, that the 0.1 names are unknown, and the ids in ReleaseGroup and in the lock rule of manual override. Two fixes have nothing to do with ion-lan: `test_events_are_stored_and_read_back` stored an event dated 2026-11-29 in a history that keeps 30 days, so it failed from 2026-12-29 on (the event is now a day old); and `Harness.children()` read each child's name in a request of its own, which raced with a regrouping (`test_regrouping` failed once in four runs; the names now come with the browse).

Merge order: ion-lan-python#1, ion-lan-python#2, then this branch. ion-lan-python#3 only changes words in ion-lan's messages and docs, and the suite passes on it too.

## How it was tested

asyncua 2.1.0, pytest 9.2.0, anyio 4.17.0, aiosqlite 0.22.1, httpx 0.29.0, cryptography 51.0.1 (the sandbox has no `openssl` command), ruff 0.17.8, and the simulator of ion-lan-simulator 9245318, the submodule commit of both ion-lan-python heads. Each run used its own virtual environment.

| ion-lan | Python | Simulator found through | Result |
|---|---|---|---|
| 0.3.0, ion-lan-python#2 at 226db74, wheel | 3.12.13 | `ION_LAN_SIMULATOR` | 109 passed, 0 skipped |
| 0.3.0, ion-lan-python#3 at 088fde0, wheel | 3.12.13 | `ION_LAN_SIMULATOR` | 109 passed, 0 skipped |
| 0.3.0, ion-lan-python#2 at 226db74, `pip install -e` of the checkout | 3.12.13 | the fallback, in the submodule | 109 passed, 0 skipped |
| 0.3.0, ion-lan-python#2 at 226db74, wheel | 3.10.20 | `ION_LAN_SIMULATOR` | 109 passed, 0 skipped |
| 0.3.0, ion-lan-python#2 at f79ce5f (its head at 18:23 UTC), from a clone | 3.12.13 | `ION_LAN_SIMULATOR` | 109 passed, 0 skipped |
| 0.2.0 (ion-lan-python bb2902a), with the version 0.1 code (main, 93a4a56) | 3.12.13 | `ION_LAN_SIMULATOR` | 104 passed, 1 failed: the dated history test |
| 0.3.0 at 226db74, with the version 0.1 code | 3.12.13 | `ION_LAN_SIMULATOR` | 77 passed, 28 failed: every reading raised AttributeError |

`ruff check .` passes.

By hand, with scratch scripts that aren't committed: `ion_sim.py relay --groups 1,1,2,2`, then `ion-opcua config.ini` with only the relay's address and port, `https = off` and an endpoint, then an asyncua client.

- **Browse.** `Circuits`, display name `iON Circuits`, with `channel1` to `channel4`, `group1 (channel1, channel2)` and `group2 (channel3, channel4)`. Node IDs such as `ns=2;s=Circuits.channel1.Voltage`.
- **Readings.** `channel3.Group` is `"group2"` (String) and `group1.Channels` is `["channel1", "channel2"]` (String[]). The measurements are Good.
- **Refused.** `group2.SwitchGroup(true)` while the group follows its schedule: BadInvalidState. `SwitchGroup` with the Int32 `2`: BadInvalidArgument. `SetGroupMode("2")`: BadInvalidArgument. The numbered node IDs of version 0.1 (`SmartRelay.Group2.SwitchGroup`, `Circuits.Group2.SwitchGroup`, `Circuits.Channel1.Voltage`): BadNodeIdUnknown. The simulator's relays didn't move.
- **Switch.** `group2.SetGroupMode("manual_override")`, then `group2.SwitchGroup(true)`: `group2.On`, `channel3.RelayOn` and `channel4.RelayOn` read true, and so do the simulator's relays.
- **Events.** The subscription got "channel3 and channel4 switched on", with `ChannelsOnBefore` `["channel1", "channel2"]` and `ChannelsOnAfter` `["channel1", "channel2", "channel3", "channel4"]`, and, for a dip that the simulator logged on channel3, "Voltage dip on channel3: 190.5 V for 0.08 s" with `Channel` `"channel3"` and `SourceName` `channel3`. The event history had those two, the power-up and the clock event.
- **Files.** The defaults wrote `circuits_history.db` and `sync_state.json`. SIGTERM ended the server with status 0. The same run on #3's wheel printed the same.
- **Upgrade.** Version 0.1 on ion-lan 0.2.0, then version 0.2, with one `history_file` and `sync_state.json`: version 0.2 carried on from the cursor that 0.1 saved (`events_idx` 2) and copied only the swell injected after it. The file kept the 50 `2_SmartRelay...` tables of 0.1, with its 2 event rows, unread, next to the 62 `2_Circuits...` tables of 0.2.
- **Install.** The README's install steps, from fresh clones of ion-lan-python#2's branch and of this branch: `ion-opcua --version` prints 0.2.0, with ion-lan 0.3.0 and asyncua 2.1.0.

## Not checked

- A real relay, and OPC UA clients other than asyncua 2.1, such as UaExpert, Ignition, Kepware or node-opcua, as for version 0.1. Lower-case browse names and empty String[] event fields are plain OPC UA, but no other client read them.
- Python 3.11, 3.13 and 3.14. The suite ran on 3.10, the oldest the package supports, and on 3.12.
- CI. There is none, as before.

## Follow-up

- ion-lan's error messages give Python advice, such as `set_mode(RelayMode.MANUAL_OVERRIDE, "group2")`, and the server logs them as they are, as version 0.1 did. The OPC UA equivalent, `group2.SetGroupMode("manual_override")`, would suit the server's log better; ion-node-red rewrites the advice for its messages.

## Open for Gonçalo

- **Browse names are the ids**, in lower case (`channel1`, `group1`), next to PascalCase variables (`Voltage`). So the values that name a channel or a group are the browse names of their objects. `Channel1` and `Group1` would follow the usual OPC UA casing, but would give each id a second spelling.
- **The root object is `Circuits`**, and the namespace `http://ionelectricity.com/UA/Circuits/`, after the product. ion-lan#7 says never to call a channel or a group a circuit; this names the product, not a channel, but a reader could still take `Circuits.channel1` for one of several circuits. `Relay` would avoid that.
- **RelayChangedEventType** lists the channels that were on (`ChannelsOnBefore`, `ChannelsOnAfter`) instead of four booleans by position. Lists of the channels that switched on and off, or a field per channel, would also follow the rule.
- **No migration.** The old history stays in the old file, since its tables are named after the old node IDs, and the state file carries on, so the new history starts with the next event. Fine while there are no users.
- **Private dependencies.** The README tells readers of this public repository to clone ion-lan-python, and the tests need ion-lan-simulator. Both are private, so others can't follow those steps until they are public or ion-lan is on PyPI.

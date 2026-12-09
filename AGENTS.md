# AGENTS.md

Notes for agents working in this repo.

## What this is

`dbus-acsystem` is a Victron Venus OS service. It watches the D-Bus for
`com.victronenergy.multi.*` services (Multi RS / HS19 inverter/chargers;
the Inverter RS is not included) and does two things:

1. **Aggregates** their data into one `com.victronenergy.acsystem.<gateway>_sys<N>`
   service per system. Units are grouped by `/N2kSystemInstance`.
2. **Synchronises** settings and control paths across all units in the group.

The service keeps no state of its own. The only thing it stores in
localsettings is `/Settings/AcSystem/<instance>/CustomName` (plus registering
`/Settings/Alarm/System/GridLost`). Everything else lives on the RS units.
README.md documents the public D-Bus paths. Keep it updated when you add or
change paths.

## Layout

- [dbus-acsystem.py](dbus-acsystem.py): entry point, holds `VERSION`.
  - `Service`: the published acsystem service (the "leader"). Its
    `subservices` is the set of `RsService` units it represents. The `_set_*`
    handlers fan writes out to the units.
  - `SystemMonitor`: discovers multi services. On `serviceAdded` it waits for
    the essential paths, then either joins an existing leader (and pushes the
    leader's synchronised values to the new unit) or creates a new leader on
    a **separate bus connection** from `make_bus()`. `itemsChanged` propagates
    synchronised paths between units and updates summaries. A
    `/N2kSystemInstance` change triggers remove + re-add.
  - `calculate(leader)`: one pass that sums or picks AC/DC values
    (P, I, V, F, SoC, DC) over all units, plus NumberOfPhases/Inputs and
    ActiveInput, then calls `update_powerguard()`. `calculation_loop` runs it
    once a second. Tests call `calculate()` directly.
- [rsservice.py](rsservice.py): `RsService`, the client wrapper for one
  multi unit. Class-level tables drive most behaviour:
  - `synchronised_paths`: values copied between all units and the leader.
  - `alarm_settings`: also synchronised.
  - `summaries`: path → `Summary` strategy (All/Any/Max/Min/First/Sum/
    DeviceState/OptionalAlarm).
  - `paths`: everything subscribed to. Must include anything read via `get_value`.
- [summary.py](summary.py): the `Summary` strategies. `SettingMixin` makes a
  summary depend on a localsettings value (used for GridLost).
- [settings.py](settings.py): monitor for `com.victronenergy.settings`.
- `ext/aiovelib`: git submodule (victronenergy/aiovelib) with the
  async D-Bus service/client framework and its test doubles
  (`aiovelib.test.client.MockMonitor`, `aiovelib.test.localsettings.MockSettingsMonitor`).
  It may not be checked out. If so, run `git submodule update --init`.
- `ext/libpowerguard`: git submodule (victronenergy/libpowerguard). Only
  `aiovelib/powerguard.py` is used. It is tracked on the `ncitoleux/aiovelib`
  branch until the aiovelib helper is merged into main.

## Adding a path (common change)

- Synchronised only: add it to `RsService.synchronised_paths`, then add an
  item in the generic "Paths that are just synchronised" loop in `Service.__init__`.
- Summarised: add it to the right group in `RsService.summaries`. Items are
  created automatically.
- Needs custom fan-out (splitting a setpoint, etc.): add an explicit item with
  an `onchange`, or use `ForcedIntegerItem`/`ForcedDoubleItem` when writes must
  act even if the value is unchanged. Also add the path to `RsService.paths`.
- Update README.md.

## Behaviours to know

- `/Mode` is written to **one** unit only (the loop in `_set_mode` returns on
  its first pass). The RS units sync the switch position themselves.
- `/Ess/AcPowerSetpoint` is divided over AC-connected units only
  (`ActiveInput != 0xF0`). `/Ess/InverterPowerSetpoint` is divided over all units.
  `/Ess/BatteryDischargeSetpoint` is split in proportion to each unit's
  `/Ess/BatteryDischargeCapacity`.
- `/Pv/L<n>/AcCoupledPower` is only sent to units that have `seen()` the path.
- `HasDynamicEssSupport` needs a minimum firmware for every unit. See the
  product-ID ranges in `update_capabilities`.
- When the last unit leaves a leader, the leader is deleted from `_leaders`
  **before** close/disconnect so the D-Bus name is released before a
  replacement leader requests it. This fixed a real bug (commit b73a329).
- PowerGuard (`Service.update_powerguard` and the `_powerguard_*` methods):
  - A direction is published only when every unit has seen its limit path
    (`POWERGUARD_LIMIT_PATHS`). There is one current path per phase in
    `/Ac/NumberOfPhases`, so nothing is published until the first
    `calculate()`.
  - The resulting power limit is written **as is** to every unit, not
    split. Current limits become `min(Ix * Vx) * phases`, using the AC-in
    voltage or `NOMINAL_VOLTAGE`. `None` (inactive, or no limit) invalidates
    the unit's path.
  - The units time the limit paths out after 60s. `refresh_powerguard()`,
    called from `calculate()`, rewrites each active limit every
    `POWERGUARD_REFRESH_INTERVAL` (20s), with one timestamp per direction.
  - The limit is recomputed when the configuration changes. It is also
    pushed to joining units, which clears stale limits.
- Quirk: `ForcedDoubleItem.__init__` calls `IntegerItem.__init__`. It works,
  but be aware of it if you touch item types.

## Style

- Tabs for indentation. Docstrings use tab-indented continuation lines.
- Python 3.12 in CI. Imports try `dbus_fast` and fall back to `dbus_next`.

## Testing

```
git submodule update --init          # if ext/aiovelib is empty
pip install -e ./ext/aiovelib[test]  # dbus-fast, pytest, pytest-asyncio
python -m pytest tests/ ext/aiovelib/tests/ -v
```

- `pytest.ini` sets `asyncio_mode = auto`, so test functions can just be `async def`.
- [conftest.py](conftest.py) puts the repo root and aiovelib on `sys.path` and
  loads the hyphenated `dbus-acsystem.py` by file path (`load_acsystem()` /
  the `acsystem` fixture).
- [tests/helpers.py](tests/helpers.py): `MockSystemMonitor` (MockMonitor +
  SystemMonitor), `FakeBus`/`make_bus`, `patch_settings(monkeypatch)`, which
  swaps in the in-memory localsettings, and `build_unit_values()`, which
  returns a realistic multi path set. Drive tests with
  `monitor.add_service(name, values)` and `monitor.update_service(name, values)`.
- `make testinstall` checks that the install layout runs `--help`.

## Release / install

- A release is a separate commit titled `vX.YY` that only bumps `VERSION` in
  dbus-acsystem.py. Don't bump it unless asked.
- `make install` copies `FILES` + `LIBS` into `$(DESTDIR)$(bindir)`. **A new
  module or aiovelib file must be added to the Makefile**, or it won't ship.
- Run locally against a session bus with `./dbus-acsystem.py --dbus session --debug`.

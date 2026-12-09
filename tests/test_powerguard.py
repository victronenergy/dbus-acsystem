""" PowerGuard on the acsystem service: limits written to the /PowerGuard
	paths of the leader are applied to /Ess/AcPowerConsumeLimit and
	/Ess/AcPowerFeedInLimit of every multi. """

import asyncio

from helpers import (
	MockSystemMonitor, make_bus, patch_settings, build_unit_values, FakeBus,
	acsystem)

CONSUME = "/Ess/AcPowerConsumeLimit"
FEEDIN = "/Ess/AcPowerFeedInLimit"

PG_CONSUMPTION = "/PowerGuard/Consumption"
PG_PRODUCTION = "/PowerGuard/Production"


def unit_values(instance=1, phases=1, voltage=230.0, limits=True, **kwargs):
	values = build_unit_values(instance=instance, **kwargs)
	for phase in range(1, phases + 1):
		values[f"/Ac/Out/L{phase}/P"] = 0.0
		values[f"/Ac/In/1/L{phase}/V"] = voltage
	if limits:
		values[CONSUME] = None
		values[FEEDIN] = None
	return values


async def make_system(monkeypatch, *units):
	""" A monitor with one leader for `units` (value dicts), after one
	    calculation pass. Returns (monitor, leader, [rs, ...]). """
	patch_settings(monkeypatch)
	monitor = await MockSystemMonitor.create(FakeBus(), make_bus)
	services = []
	for i, values in enumerate(units):
		services.append(await monitor.add_service(
			f"com.victronenergy.multi.test{i}",
			dict(values, **{"/Devices/0/Nad": i})))
	leader = monitor.get_leader(1)
	acsystem.calculate(leader)
	await settle()
	return monitor, leader, services


async def settle():
	""" Let the set_value_async tasks run. """
	for _ in range(3):
		await asyncio.sleep(0)


def write(leader, path, value):
	return leader.get_item(path).set_value(value)


async def test_paths_follow_phase_count(monkeypatch):
	monitor, leader, _ = await make_system(monkeypatch, unit_values(phases=3))

	for d in (PG_CONSUMPTION, PG_PRODUCTION):
		assert leader.get_item(f"{d}/Active").value == 0
		assert leader.get_item(f"{d}/Ac/Power").value == -1
		for phase in range(1, 4):
			assert leader.get_item(f"{d}/Ac/L{phase}/Current").value == -1


async def test_no_paths_before_phases_known(monkeypatch):
	patch_settings(monkeypatch)
	monitor = await MockSystemMonitor.create(FakeBus(), make_bus)
	await monitor.add_service("com.victronenergy.multi.test", unit_values())

	assert monitor.get_leader(1).get_item(f"{PG_CONSUMPTION}/Active") is None


async def test_direction_needs_support_on_every_unit(monkeypatch):
	old = unit_values(limits=False)
	old[CONSUME] = None # consumption only
	monitor, leader, _ = await make_system(monkeypatch, unit_values(), old)

	assert leader.get_item(f"{PG_CONSUMPTION}/Active") is not None
	assert leader.get_item(f"{PG_PRODUCTION}/Active") is None


async def test_power_limit_applied_as_is_to_every_unit(monkeypatch):
	monitor, leader, units = await make_system(monkeypatch,
		unit_values(), unit_values())

	assert write(leader, f"{PG_CONSUMPTION}/Ac/Power", 5000) == 0
	assert write(leader, f"{PG_CONSUMPTION}/Active", 1) == 0
	assert write(leader, f"{PG_PRODUCTION}/Ac/Power", 3000) == 0
	assert write(leader, f"{PG_PRODUCTION}/Active", 1) == 0
	await settle()

	for rs in units:
		assert rs.get_value(CONSUME) == 5000
		assert rs.get_value(FEEDIN) == 3000


async def test_inactive_limit_is_not_applied(monkeypatch):
	monitor, leader, (rs,) = await make_system(monkeypatch, unit_values())

	write(leader, f"{PG_CONSUMPTION}/Ac/Power", 5000)
	await settle()

	assert rs.get_value(CONSUME) is None


async def test_removed_limit_invalidates_unit_path(monkeypatch):
	monitor, leader, (rs,) = await make_system(monkeypatch, unit_values())

	write(leader, f"{PG_CONSUMPTION}/Ac/Power", 5000)
	write(leader, f"{PG_CONSUMPTION}/Active", 1)
	await settle()
	assert rs.get_value(CONSUME) == 5000

	write(leader, f"{PG_CONSUMPTION}/Active", 0)
	await settle()
	assert rs.get_value(CONSUME) is None

	# Active, but no limit set
	write(leader, f"{PG_CONSUMPTION}/Ac/Power", -1)
	write(leader, f"{PG_CONSUMPTION}/Active", 1)
	await settle()
	assert rs.get_value(CONSUME) is None


async def test_most_restricted_phase_applies_to_all_phases(monkeypatch):
	monitor, leader, (rs,) = await make_system(monkeypatch,
		unit_values(phases=3, voltage=230.0))

	write(leader, f"{PG_CONSUMPTION}/Active", 1)
	write(leader, f"{PG_CONSUMPTION}/Ac/L1/Current", 16)
	write(leader, f"{PG_CONSUMPTION}/Ac/L2/Current", 10)
	await settle()
	assert rs.get_value(CONSUME) == 10 * 230.0 * 3

	# A more restrictive power limit wins
	write(leader, f"{PG_CONSUMPTION}/Ac/Power", 4000)
	await settle()
	assert rs.get_value(CONSUME) == 4000


async def test_current_uses_nominal_voltage_when_unmeasured(monkeypatch):
	monitor, leader, (rs,) = await make_system(monkeypatch,
		unit_values(voltage=0.0))

	write(leader, f"{PG_PRODUCTION}/Active", 1)
	write(leader, f"{PG_PRODUCTION}/Ac/L1/Current", 10)
	await settle()
	assert rs.get_value(FEEDIN) == 10 * acsystem.NOMINAL_VOLTAGE


async def test_negative_limit_rejected(monkeypatch):
	monitor, leader, _ = await make_system(monkeypatch, unit_values())

	assert write(leader, f"{PG_CONSUMPTION}/Ac/Power", -5) == 1
	assert leader.get_item(f"{PG_CONSUMPTION}/Ac/Power").value == -1


async def test_joining_unit_gets_current_limit(monkeypatch):
	monitor, leader, _ = await make_system(monkeypatch, unit_values())

	write(leader, f"{PG_CONSUMPTION}/Ac/Power", 5000)
	write(leader, f"{PG_CONSUMPTION}/Active", 1)

	values = unit_values()
	values[CONSUME] = 1234.0 # stale limit
	values[FEEDIN] = 4321.0
	rs = await monitor.add_service("com.victronenergy.multi.new",
		dict(values, **{"/Devices/0/Nad": 7}))
	await settle()

	assert rs.get_value(CONSUME) == 5000
	assert rs.get_value(FEEDIN) is None


async def test_dropped_phase_recomputes_limit(monkeypatch):
	monitor, leader, (rs,) = await make_system(monkeypatch,
		unit_values(phases=3))

	write(leader, f"{PG_CONSUMPTION}/Active", 1)
	write(leader, f"{PG_CONSUMPTION}/Ac/L3/Current", 5)
	await settle()
	assert rs.get_value(CONSUME) == 5 * 230.0 * 3

	# L2 and L3 go away: their current paths and limits too
	monitor.update_service("com.victronenergy.multi.test0",
		{"/Ac/Out/L2/P": None, "/Ac/Out/L3/P": None})
	acsystem.calculate(leader)
	await settle()

	assert leader.get_item(f"{PG_CONSUMPTION}/Ac/L3/Current") is None
	assert rs.get_value(CONSUME) is None


async def test_active_limit_is_rewritten_before_timeout(monkeypatch):
	now = [1000.0]
	monkeypatch.setattr(acsystem.time, "monotonic", lambda: now[0])
	monitor, leader, (rs,) = await make_system(monkeypatch, unit_values())

	write(leader, f"{PG_CONSUMPTION}/Ac/Power", 5000)
	write(leader, f"{PG_CONSUMPTION}/Active", 1)
	await settle()

	# The unit times the limit out after 60s
	monitor.update_service("com.victronenergy.multi.test0", {CONSUME: None})

	now[0] += acsystem.POWERGUARD_REFRESH_INTERVAL - 1
	acsystem.calculate(leader)
	await settle()
	assert rs.get_value(CONSUME) is None # not due yet

	now[0] += 1
	acsystem.calculate(leader)
	await settle()
	assert rs.get_value(CONSUME) == 5000

	# Unset directions are not rewritten
	monitor.update_service("com.victronenergy.multi.test0", {FEEDIN: 1.0})
	now[0] += acsystem.POWERGUARD_REFRESH_INTERVAL
	acsystem.calculate(leader)
	await settle()
	assert rs.get_value(FEEDIN) == 1.0


async def test_directions_are_refreshed_independently(monkeypatch):
	now = [1000.0]
	monkeypatch.setattr(acsystem.time, "monotonic", lambda: now[0])
	monitor, leader, (rs,) = await make_system(monkeypatch, unit_values())

	write(leader, f"{PG_PRODUCTION}/Ac/Power", 3000)
	write(leader, f"{PG_PRODUCTION}/Active", 1)
	await settle()
	monitor.update_service("com.victronenergy.multi.test0", {FEEDIN: None})

	# A consumption change must not postpone the production refresh
	now[0] += acsystem.POWERGUARD_REFRESH_INTERVAL - 5
	write(leader, f"{PG_CONSUMPTION}/Ac/Power", 5000)
	write(leader, f"{PG_CONSUMPTION}/Active", 1)

	now[0] += 5
	acsystem.calculate(leader)
	await settle()
	assert rs.get_value(FEEDIN) == 3000

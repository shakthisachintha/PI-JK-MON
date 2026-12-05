import asyncio
import copy
from datetime import datetime, timedelta

import pytest

from ray_vault.inverter.profiles import hf
from ray_vault.rules.engine import MIN_ACTIVE_S, MIN_IDLE_S, RulesEngine
from ray_vault.rules.model import RuleError, parse_rule
from ray_vault.rules.templates import TEMPLATES
from tests.conftest import PIN, make_env
from tests.test_inverter import connected

THURSDAY = datetime(2026, 12, 3)  # a Thursday
SBU, UTI = 2, 1
CSO, SNU = 0, 2


class Clock:
    def __init__(self, t: datetime) -> None:
        self.t = t

    def __call__(self) -> datetime:
        return self.t

    def at(self, hh: int, mm: int, day: datetime = THURSDAY) -> None:
        self.t = day.replace(hour=hh, minute=mm)

    def advance(self, minutes: float) -> None:
        self.t += timedelta(minutes=minutes)


def template(tid: str, **changes) -> dict:
    rule = copy.deepcopy(next(t["rule"] for t in TEMPLATES if t["id"] == tid))
    rule.update(changes)
    return rule


@pytest.fixture
def rig(tmp_path):
    env = make_env(tmp_path)
    connected(env)
    clock = Clock(THURSDAY.replace(hour=16, minute=55))
    metrics = {"soc": 60.0, "battery_voltage": 26.0, "pv_power": 0, "load_power": 300, "grid_voltage": 230}
    eng = RulesEngine(env.store, env.writer, env.ctx.controller, lambda: metrics, clock=clock)
    eng.load()
    env.ctx.rules = eng

    def tick():
        async def go():
            await eng.tick()
            await env.writer.flush()

        asyncio.run(go())

    def create(rule: dict) -> int:
        r = env.client.post("/api/rules", json=rule, headers={"X-Control-Pin": PIN})
        assert r.status_code == 200, r.text
        return r.json()["id"]

    def regs():
        return env.inverter.bus.regs[0xE204], env.inverter.bus.regs[0xE20F]

    def events():
        return [e["type"] for e in reversed(env.store.events(source="rules"))]

    yield env, eng, clock, metrics, tick, create, regs, events
    env.store.close()


# --- model ----------------------------------------------------------------------


def test_window_crossing_midnight_belongs_to_the_day_it_opened():
    r = parse_rule(template("evening_reserve", window_start="22:00", window_end="06:00", days=[3]), hf.PROFILE)
    assert r.window(THURSDAY.replace(hour=23)) == "2026-12-03"
    assert r.window(THURSDAY.replace(day=4, hour=5)) == "2026-12-03"  # Friday morning, Thursday's window
    assert r.window(THURSDAY.replace(day=4, hour=23)) is None  # Friday evening: not a selected day
    assert r.window(THURSDAY.replace(hour=12)) is None
    all_day = parse_rule(template("soc_floor"), hf.PROFILE)
    assert all_day.window(THURSDAY.replace(hour=3)) == "2026-12-03"


def test_rule_validation():
    for tpl in TEMPLATES:
        parse_rule(tpl["rule"], hf.PROFILE)
    bad = [
        ({"actions": {"over_voltage": 30}}, "can't change over_voltage"),
        ({"actions": {"output_priority": 7}}, "must be one of"),
        ({"window_start": "25:00"}, "time like"),
        ({"stop_when": {"metric": "soc", "op": ">=", "value": 45}}, "both true"),  # start < 50, stop >= 45
        ({"days": []}, "at least one day"),
        ({"max_minutes": 0}, "max_minutes"),
        ({"start_when": {"metric": "humidity", "op": "<", "value": 1}}, "metric must be"),
    ]
    for change, msg in bad:
        with pytest.raises(RuleError, match=msg):
            parse_rule(template("evening_reserve", **change), hf.PROFILE)


# --- engine -----------------------------------------------------------------------


def test_evening_reserve_charges_from_grid_and_puts_settings_back(rig):
    env, eng, clock, metrics, tick, create, regs, events = rig
    rid = create(template("evening_reserve", dry_run=False))
    assert regs() == (SBU, CSO)
    metrics["soc"] = 45
    tick()  # 16:55: window not open yet
    assert regs() == (SBU, CSO) and eng.states[rid].status == "idle"

    clock.at(17, 0)
    tick()
    assert regs() == (UTI, SNU)  # load on mains (so mains can charge) and mains charging allowed
    assert eng.states[rid].status == "active"

    metrics["soc"] = 53
    clock.advance(MIN_ACTIVE_S / 60 - 1)
    tick()
    assert eng.states[rid].status == "active"  # reached the stop SOC, but not active long enough yet
    clock.advance(2)
    tick()
    assert regs() == (SBU, CSO) and eng.states[rid].status == "idle"
    assert events()[-3:] == ["rule_started", "rule_ended", "rule_restored"]
    details = [e["detail"] for e in env.store.events(source="inverter")]
    assert any("by rule:Evening reserve" in d for d in details)

    metrics["soc"] = 45  # discharges again: waits MIN_IDLE_S before starting again
    clock.advance(1)
    tick()
    assert eng.states[rid].status == "idle"
    clock.advance(MIN_IDLE_S / 60)
    tick()
    assert eng.states[rid].status == "active"


def test_charging_continues_past_the_window_until_the_stop_soc(rig):
    env, eng, clock, metrics, tick, create, regs, events = rig
    rid = create(template("evening_reserve", dry_run=False))
    metrics["soc"] = 40
    clock.at(18, 58)
    tick()
    clock.at(19, 30)
    tick()
    assert eng.states[rid].status == "active" and regs() == (UTI, SNU)
    clock.at(22, 59)  # max_minutes 240 reached
    tick()
    assert eng.states[rid].status == "idle" and regs() == (SBU, CSO)
    clock.advance(30)
    tick()  # outside the window, and blocked for the rest of this window anyway
    assert eng.states[rid].status == "idle"


def test_dry_run_only_logs(rig):
    env, eng, clock, metrics, tick, create, regs, events = rig
    rid = create(template("evening_reserve"))  # templates start in dry run
    writes = list(env.inverter.bus.writes)
    metrics["soc"] = 45
    clock.at(17, 0)
    tick()
    assert eng.states[rid].status == "dry_run" and "would set" in eng.states[rid].note
    metrics["soc"] = 55
    clock.advance(10)
    tick()
    assert eng.states[rid].status == "idle"
    assert env.inverter.bus.writes == writes and regs() == (SBU, CSO)
    assert events() == ["rule_created", "rule_dry_run", "rule_dry_run_ended"]


def test_manual_change_wins_and_is_not_overwritten(rig):
    env, eng, clock, metrics, tick, create, regs, events = rig
    rid = create(template("evening_reserve", dry_run=False))
    metrics["soc"] = 45
    clock.at(17, 0)
    tick()
    r = env.client.post(
        "/api/inverter/settings/output_priority", json={"value": 0}, headers={"X-Control-Pin": PIN}
    )  # you switch to SOL yourself
    assert r.status_code == 200
    clock.advance(1)
    tick()
    st = eng.states[rid]
    assert st.status == "idle" and st.done_window == "2026-12-03"
    assert regs() == (0, CSO)  # your SOL kept; the charger priority the rule changed is put back
    clock.advance(30)
    tick()
    assert eng.states[rid].status == "idle"  # doesn't fight you for the rest of the window


def test_restore_waits_for_the_inverter_and_survives_a_restart(rig):
    env, eng, clock, metrics, tick, create, regs, events = rig
    rid = create(template("evening_reserve", dry_run=False))
    metrics["soc"] = 45
    clock.at(17, 0)
    tick()
    # service restarts: a fresh engine picks the active rule up from the database
    eng2 = RulesEngine(env.store, env.writer, env.ctx.controller, lambda: metrics, clock=clock)
    eng2.load()
    assert eng2.states[rid].status == "active" and eng2.states[rid].saved == {
        "output_priority": SBU,
        "charge_priority": CSO,
    }
    env.inverter.state.link = "no_response"
    metrics["soc"] = 60
    clock.advance(10)
    asyncio.run(eng2.tick())
    assert eng2.states[rid].status == "restoring" and "pending" in eng2.states[rid].note
    assert regs() == (UTI, SNU)
    env.inverter.state.link = "connected"
    clock.advance(1)
    asyncio.run(eng2.tick())
    assert eng2.states[rid].status == "idle" and regs() == (SBU, CSO)


def test_two_rules_never_hold_the_same_setting(rig):
    env, eng, clock, metrics, tick, create, regs, events = rig
    evening = create(template("evening_reserve", dry_run=False))
    floor = create(template("soc_floor", dry_run=False))
    metrics["soc"] = 45
    clock.at(17, 0)
    tick()
    assert eng.states[evening].status == "active"
    metrics["soc"] = 15
    clock.advance(1)
    tick()
    assert eng.states[floor].status == "idle" and "Evening reserve controls output_priority" in eng.states[floor].note


def test_deleting_an_active_rule_restores_first(rig):
    env, eng, clock, metrics, tick, create, regs, events = rig
    rid = create(template("evening_reserve", dry_run=False))
    metrics["soc"] = 45
    clock.at(17, 0)
    tick()
    assert regs() == (UTI, SNU)
    assert env.client.delete(f"/api/rules/{rid}").status_code == 401  # PIN required
    r = env.client.delete(f"/api/rules/{rid}", headers={"X-Control-Pin": PIN})
    assert r.status_code == 200
    assert regs() == (SBU, CSO) and env.store.rules() == [] and env.store.rule_states() == {}


def test_api_lists_rules_templates_and_schema(rig):
    env, eng, clock, metrics, tick, create, regs, events = rig
    create(template("soc_floor"))
    body = env.client.get("/api/rules").json()
    assert body["writable"] and [r["name"] for r in body["rules"]] == ["SOC floor"]
    assert {t["id"] for t in body["templates"]} == {"evening_reserve", "soc_floor"}
    assert "over_voltage" not in {a["key"] for a in body["actions"]}
    assert env.client.post("/api/rules", json=template("soc_floor")).status_code == 401
    r = env.client.post(
        "/api/rules", json=template("soc_floor", actions={"over_voltage": 30}), headers={"X-Control-Pin": PIN}
    )
    assert r.status_code == 400 and "can't change over_voltage" in r.json()["error"]
    assert env.client.get("/api/events?source=rules").status_code == 200


def test_read_only_config_means_rules_cannot_write(tmp_path):
    env = make_env(tmp_path, pin="")
    connected(env)
    clock = Clock(THURSDAY.replace(hour=17))
    eng = RulesEngine(env.store, env.writer, env.ctx.controller, lambda: {"soc": 40}, clock=clock)
    rule = parse_rule(template("evening_reserve", dry_run=False), hf.PROFILE)
    rule.id = env.store.insert_rule(rule.to_dict(), 0)
    eng.load()

    async def go():
        await eng.tick()
        await env.writer.flush()

    asyncio.run(go())
    assert eng.states[rule.id].status == "idle" and "read-only" in eng.states[rule.id].note
    assert env.inverter.bus.regs[0xE204] == SBU
    env.store.close()


def test_rules_take_soc_from_the_bms_only(rig, monkeypatch):
    """The inverter's SOC is a voltage estimate that jumps when a rule moves the load to mains; never use it."""
    from ray_vault.api import routes_system

    env = rig[0]
    inv = {
        "stale": False,
        "link": "connected",
        "soc": 35,
        "battery_voltage": 25.1,
        "pv_power": 0,
        "load_power": 400,
        "grid_voltage": 230,
    }
    monkeypatch.setattr(routes_system, "inverter_current", lambda ctx: inv)

    def bms(age_s):
        monkeypatch.setattr(
            routes_system, "bms_current", lambda ctx: {"age_s": age_s, "stale": age_s > 10, "soc": 65, "voltage": 26.3}
        )
        return routes_system.rule_metrics(env.ctx)

    assert bms(2)["soc"] == 65 and bms(2)["battery_voltage"] == 26.3
    assert bms(90)["soc"] == 65  # a short BMS dropout: the last reading still counts
    m = bms(300)
    assert m["soc"] is None and m["battery_voltage"] == 25.1  # BMS gone: no SOC (not the inverter's 35)

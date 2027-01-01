"""Pausing the BMS link from the dashboard, so the JK app can connect (the BMS takes one BLE connection)."""

import asyncio

from ray_vault.bms import driver as bms_driver
from ray_vault.bms.ble_client import BleSource
from ray_vault.bms.driver import BmsDriver
from ray_vault.bms.fake import FakeSource
from ray_vault.bms.state import LINK_CONNECTED, LINK_PAUSED, State
from tests.conftest import PIN, make_env


class Clock:
    def __init__(self, t: int) -> None:
        self.t = t

    def __call__(self) -> int:
        return self.t


def make_driver(env, clock):
    state = State()
    src = FakeSource(frame_interval_s=0.01, seed=1, stats=state.ble)
    return BmsDriver(env.store, env.writer, state, src, env.cfg.storage.stale_s), state


def bms_events(env):
    return [e["type"] for e in reversed(env.store.events(source="bms"))]


def test_pause_disconnects_and_resume_reconnects(tmp_path, monkeypatch):
    env = make_env(tmp_path)
    clock = Clock(1_000_000_000_000)
    monkeypatch.setattr(bms_driver, "now_ms", clock)
    d, state = make_driver(env, clock)

    async def go():
        task = asyncio.create_task(d.run())
        await asyncio.sleep(1.0)
        assert state.link_status == LINK_CONNECTED and state.counters.frames_ok > 0

        d.pause(30, "192.168.1.20")
        await asyncio.sleep(0.2)
        assert state.link_status == LINK_PAUSED
        frames = state.counters.frames_ok
        await asyncio.sleep(0.3)
        assert state.counters.frames_ok == frames  # the link is really off

        d.resume("192.168.1.20")
        await asyncio.sleep(1.0)
        assert state.link_status == LINK_CONNECTED and state.counters.frames_ok > frames

        d.pause(1, "192.168.1.20")  # pauses end by themselves
        await asyncio.sleep(0.2)
        assert state.link_status == LINK_PAUSED
        clock.t += 61_000
        d._wake.set()
        await asyncio.sleep(1.0)
        assert state.link_status == LINK_CONNECTED

        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await env.writer.flush()

    asyncio.run(go())
    ev = bms_events(env)
    assert ev.count("ble_paused") == 2 and ev.count("ble_resumed") == 2
    resumed = [e["detail"] for e in env.store.events(source="bms") if e["type"] == "ble_resumed"]
    assert resumed == ["pause time is up", "by 192.168.1.20"]  # newest first
    env.store.close()


def test_pause_survives_a_restart(tmp_path):
    env = make_env(tmp_path)
    d, state = make_driver(env, None)

    async def go():
        d.pause(60, "192.168.1.20")
        d2, state2 = make_driver(env, None)  # service restarts: must not grab the BMS back from the app
        task = asyncio.create_task(d2.run())
        await asyncio.sleep(0.3)
        assert state2.link_status == LINK_PAUSED and state2.counters.frames_ok == 0
        assert d2.pause_status()["paused_by"] == "192.168.1.20"
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await env.writer.flush()

    asyncio.run(go())
    env.store.close()


def test_resuming_does_not_trigger_adapter_resets():
    src = BleSource("c8:47:80:71:44:d4", adapter_reset_after_s=120)
    src.ladder.last_good -= 3600  # an hour "without data" while paused
    assert src.ladder.next_action() == "reset"
    src.resumed()
    assert src.ladder.next_action() is None and src.stats.recovery_stage == "ok"


def test_api_needs_pin_and_allowed_address(tmp_path):
    env = make_env(tmp_path)
    c = env.client
    assert c.post("/api/bms/pause", json={"minutes": 30}).status_code == 401
    assert c.post("/api/bms/pause", json={"minutes": 0}, headers={"X-Control-Pin": PIN}).status_code == 400
    r = c.post("/api/bms/pause", json={"minutes": 30}, headers={"X-Control-Pin": PIN})
    assert r.status_code == 200 and r.json()["paused"] and r.json()["paused_by"] == "192.168.1.20"
    env.ctx.bms.state.link_status = LINK_PAUSED  # as the running driver would
    assert c.get("/api/bms/link").json()["paused"] is True
    assert c.get("/api/system").json()["ble"]["paused_until"] is not None
    health = c.get("/api/health").json()
    assert health["devices"]["bms"]["stale"] and health["devices"]["bms"]["link"] == "paused"
    assert "bms" not in [k for k, v in health["devices"].items() if v["stale"] and v["link"] != "paused"]
    r = c.post("/api/bms/resume", headers={"X-Control-Pin": PIN})
    assert r.status_code == 200 and r.json()["paused"] is False
    assert c.post("/api/pause", json={"minutes": 30}, headers={"X-Control-Pin": PIN}).status_code in (404, 405)
    env.store.close()

    outside = make_env(tmp_path / "o", client="203.0.113.9")
    r = outside.client.post("/api/bms/pause", json={"minutes": 30}, headers={"X-Control-Pin": PIN})
    assert r.status_code == 403
    outside.store.close()

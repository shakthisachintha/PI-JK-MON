"""Remote access: settings can only be changed from the home network or Tailscale, also behind `tailscale serve`."""

import pytest
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from ray_vault.api.app import create_app
from ray_vault.core.config import ConfigError, load_config
from ray_vault.core.netaccess import address_allowed, parse_networks
from ray_vault.rules.engine import RulesEngine
from tests.conftest import PIN, make_env
from tests.test_inverter import connected
from tests.test_rules import template


def test_default_allowlist_is_home_networks_and_tailscale():
    cfg, _ = load_config(None, env={})
    nets = parse_networks(cfg.control.allow_from)
    for ok in (
        "127.0.0.1",
        "::1",
        "192.168.1.20",
        "10.0.0.7",
        "172.20.1.1",
        "100.101.102.103",
        "fd7a:115c:a1e0::1",
        "fe80::1%wlan0",
        "::ffff:192.168.1.20",
    ):
        assert address_allowed(ok, nets), ok
    for bad in ("8.8.8.8", "203.0.113.9", "2001:db8::1", "testclient", ""):
        assert not address_allowed(bad, nets), bad
    assert address_allowed("8.8.8.8", parse_networks(["*"]))


def test_allow_from_from_file_and_environment(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[control]\nallow_from = ["192.168.1.0/24", "100.64.0.0/10"]\n')
    cfg, explicit = load_config(p, env={})
    assert cfg.control.allow_from == ["192.168.1.0/24", "100.64.0.0/10"] and "control.allow_from" in explicit
    cfg, _ = load_config(p, env={"RAYVAULT_CONTROL_ALLOW_FROM": "192.168.1.5, 127.0.0.1"})
    assert cfg.control.allow_from == ["192.168.1.5", "127.0.0.1"]
    p.write_text('[control]\nallow_from = ["home"]\n')
    with pytest.raises(ConfigError, match="allow_from"):
        load_config(p, env={})


def test_outside_address_is_read_only_even_with_the_right_pin(tmp_path):
    env = make_env(tmp_path, client="203.0.113.9")
    connected(env)
    env.ctx.rules = RulesEngine(env.store, env.writer, env.ctx.controller, lambda: {})
    s = env.client.get("/api/inverter/settings").json()
    assert s["writable"] is False and s["read_only_reason"] == "address" and s["client"] == "203.0.113.9"
    assert all(not i["writable"] for g in s["groups"] for i in g["settings"])
    r = env.client.post("/api/inverter/settings/output_priority", json={"value": 1}, headers={"X-Control-Pin": PIN})
    assert r.status_code == 403 and "home network or Tailscale" in r.json()["error"]
    for _ in range(6):  # wrong PINs from outside are refused before the PIN check: no lockout bookkeeping
        env.client.post("/api/inverter/settings/output_priority", json={"value": 1}, headers={"X-Control-Pin": "0"})
    assert not env.ctx.controller.guard._failures and not env.ctx.controller.guard._locked_until
    assert env.client.post("/api/rules", json=template("soc_floor"), headers={"X-Control-Pin": PIN}).status_code == 403
    rules = env.client.get("/api/rules").json()
    assert rules["writable"] is False and rules["read_only_reason"] == "address"
    assert env.client.get("/api/overview").status_code == 200  # reading still works
    env.store.close()


def test_lan_client_can_write(env):
    connected(env)
    s = env.client.get("/api/inverter/settings").json()
    assert s["writable"] is True and s["read_only_reason"] is None
    r = env.client.post("/api/inverter/settings/output_priority", json={"value": 1}, headers={"X-Control-Pin": PIN})
    assert r.status_code == 200


def test_behind_tailscale_serve_the_forwarded_address_counts(tmp_path):
    env = make_env(tmp_path)
    connected(env)
    # what uvicorn does with proxy_headers=True, forwarded_allow_ips="127.0.0.1,::1"
    app = ProxyHeadersMiddleware(create_app(env.ctx, static_dir=None), trusted_hosts="127.0.0.1,::1")
    via_serve = TestClient(app, client=("127.0.0.1", 40000))
    hdr = {"X-Control-Pin": PIN}

    r = via_serve.post(
        "/api/inverter/settings/output_priority",
        json={"value": 1},
        headers={**hdr, "X-Forwarded-For": "100.101.102.103"},
    )
    assert r.status_code == 200
    assert any("by 100.101.102.103" in e["detail"] for e in env.store.events(source="inverter"))

    # a proxy that forwards a public address (e.g. Tailscale Funnel) gets no write access
    r = via_serve.post(
        "/api/inverter/settings/output_priority", json={"value": 2}, headers={**hdr, "X-Forwarded-For": "8.8.8.8"}
    )
    assert r.status_code == 403

    # the header is ignored from anyone but localhost, so it can't be used to fake a home address
    direct = TestClient(app, client=("203.0.113.9", 40000))
    r = direct.post(
        "/api/inverter/settings/output_priority", json={"value": 2}, headers={**hdr, "X-Forwarded-For": "192.168.1.2"}
    )
    assert r.status_code == 403
    env.store.close()

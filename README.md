# Ray Vault

Monitors and controls the Ray Vault power system from a Raspberry Pi: a **JK BMS** over Bluetooth LE and an
**SRNE HF2430 inverter** over Modbus RS485. Every reading goes into SQLite; a REST API and a web dashboard are
served on the LAN, and inverter settings can be changed from the dashboard behind a PIN.
The original single-device design is in [raspberry-pi-spec.md](raspberry-pi-spec.md).

```
JK BMS ──BLE──────▶ ┌─────────────── one Python process (asyncio) ───────────────┐
                    │ bms driver ─┐                                               │
SRNE ──RS485/USB──▶ │ inverter ───┼─▶ sampler ─▶ SQLite (WAL) ◀─ rollup/retention │
inverter            │ driver    ◀─┼── controls (PIN, validation, BMS guardrails)  │
                    │ watchdog    └─▶ FastAPI ─▶ /api/* + Next.js dashboard :8080 │
                    └─────────────────────────────────────────────────────────────┘
```

**Reliability:** each device driver runs in its own supervised task, so a crash or a dead link on one device
never stops the other, the database or the API. Both links recover by themselves (see *Link recovery*), and a
systemd watchdog restarts the service if the event loop or the database ever hangs.

## Layout

| Path | What |
|---|---|
| `ray_vault/core/` | Config, SQLite store and migrations, generic time series (`timeseries.py`), service supervisor, Pi stats, systemd watchdog |
| `ray_vault/bms/` | JK BMS: `protocol.py` (pure frame codec, **all offsets live here**), BLE client + recovery, RSSI, fake source, driver |
| `ray_vault/inverter/` | SRNE: `registers.py` (register/setting model), `profiles/hf.py` (HF2430 map), `bus.py` (Modbus), driver, `controls.py`, fake, probe |
| `ray_vault/api/` | FastAPI routers: `routes_bms.py`, `routes_inverter.py`, `routes_system.py` |
| `ray_vault/static/` | Built dashboard (generated, git-ignored) |
| `web/` | Next.js dashboard (TypeScript, Tailwind, React Query, Chart.js): Overview, Battery, Inverter, System |
| `deploy/` | systemd unit, polkit rule, `install.sh`, `deploy.sh` |
| `docs/inverter/` | SRNE Modbus protocol PDFs |
| `widgets/` | iPhone (Scriptable) and Mac menu bar (SwiftBar) widgets |

## Develop on a laptop (no hardware needed)

```bash
uv venv && uv pip install -e ".[dev]"
.venv/bin/pytest
.venv/bin/python -m ray_vault --fake                  # fake BMS + fake inverter, http://localhost:8080 (PIN 1234)
.venv/bin/python -m ray_vault --fake --seed-days 30   # prefill 30 days of synthetic history first

cd web && bun install && bun run dev    # dashboard with hot reload on :3000, talking to the API on :8080
cd web && bun run build                 # static export copied into ray_vault/static
```

`--fake` uses `./ray-vault-fake.db` unless `[storage] db_path` is set. The fake inverter keeps its settings in
memory, so every control works end to end.

## Deploy to the Pi

```bash
./deploy/deploy.sh                           # on the Pi: build and install in place
./deploy/deploy.sh user@raspberrypi.local    # from another computer: build, copy to ~/ray-vault on the Pi, install
```

Re-runs are quick: apt is skipped when the packages are present, and Python dependencies are only resolved again
when `pyproject.toml` changes. Add `--full` to force everything (e.g. after an OS upgrade).

`install.sh` creates the `rayvault` user (groups `bluetooth`, `video`, `dialout`), a venv in `/opt/ray-vault`,
`/etc/ray-vault/config.toml` (mode 640, it holds the PIN), the polkit rule and the `ray-vault` service.

**Upgrading from jkbms-pi** happens automatically on the first run: the old service is stopped and removed, the
database is copied to `/var/lib/ray-vault/ray-vault.db`, and the config to `/etc/ray-vault/config.toml` (old flat
keys keep working; commented `[inverter]`/`[control]` sections are appended). The old directories are left for you
to delete once everything works.

### Connecting the inverter

1. Plug the USB-RS485 adapter into the Pi and find its stable path: `ls /dev/serial/by-id/`.
2. In `/etc/ray-vault/config.toml` set `[inverter] enabled = true` and `port = "/dev/serial/by-id/…"`.
3. **Check the register map before trusting writes.** With the service stopped (it owns the port):

   ```bash
   sudo systemctl stop ray-vault
   sudo -u rayvault /opt/ray-vault/venv/bin/python -m ray_vault probe-inverter --config /etc/ray-vault/config.toml
   sudo systemctl start ray-vault
   ```

   The probe is read-only. Compare its output with the inverter's display (priorities, charge currents, battery
   voltages). Registers the inverter rejects are shown as `-`.
4. If writes fail with *permission denied (code 11)*, the inverter wants a password entered over Modbus. Test one
   (service stopped). The test rewrites E022 with its own value and enters the password in E203; it never sets a
   password (E202):

   ```bash
   sudo -u rayvault /opt/ray-vault/venv/bin/python -m ray_vault inverter-unlock-test \
     --config /etc/ray-vault/config.toml --password 1234
   ```

   If it reports *The password works*, set `[inverter] password = "1234"`; it is then entered before every write.
5. Set `[control] pin = "…"` to enable changes, restart, change **output priority** once from the Inverter page
   and confirm it on the inverter's display before using the other controls.

### First run against a real BMS

Set `[bms] mac`, power off any other device connected to the BMS (it accepts one BLE connection), and
`sudo systemctl restart ray-vault`. If values look wrong, capture frames with `--dump-frames` (saved next to the
database) and adjust `ray_vault/bms/protocol.py`.

Logs: `journalctl -u ray-vault -f`. Backup while running: `sqlite3 /var/lib/ray-vault/ray-vault.db ".backup /path/b.db"`.

## Inverter control and safety

Settings are defined once in the profile (`ray_vault/inverter/profiles/hf.py`) and the dashboard builds its
forms from them. Each setting carries its **keypad number** from the inverter's setup menu (section 4.2 of the HF
user manual in `docs/inverter/`), shown as `[04]` on the Inverter page, with the manual's description and range:

| Keypad | Setting | Register | | Keypad | Setting | Register |
|---|---|---|---|---|---|---|
| 01 | Output source priority | E204 | | 20 | Equalization interval | E013 |
| 02 | Output frequency (read-only) | E209 | | 22 | Power saving mode | E20C |
| 03 | AC input voltage range | E20B | | 23 | Restart after overload | E20D |
| 04 | Battery → mains voltage | E01B | | 24 | Restart after over-temperature | E20E |
| 05 | Mains → battery voltage | E022 | | 25 | Alarm buzzer | E210 |
| 06 | Charger source priority | E20F | | 26 | Beep on input source change | E211 |
| 07 | Max charge current | E20A | | 27 | Switch to mains on overload | E212 |
| 08 | Battery type (read-only) | E004 | | 28 | Max mains charge current | E205 |
| 09 | Boost charge voltage | E008 | | 35 | Under-voltage recovery point | E00B |
| 10 | Boost charge time | E012 | | 37 | Fully charged recovery point | E00A |
| 11 | Floating charge voltage | E009 | | 38 | AC output voltage (read-only) | E208 |
| 12 | Over-discharge voltage | E00D | | 57 | Stop charging current | E01C |
| 13 | Over-discharge delay | E010 | | 58 | Discharge alarm SOC | E01E |
| 14 | Under-voltage alarm | E00C | | 59 | Cut-off discharge SOC | E00F |
| 15 | Discharge limit voltage | E00E | | 60 | Cut-off charge SOC | E01D |
| 16 | Equalization enable | E206 | | 61 | Battery → mains SOC | E01F |
| 17 | Equalization voltage | E007 | | 62 | Mains → battery SOC | E020 |
| 18 | Equalization time | E011 | | — | Over-voltage disconnect | E005 |
| 19 | Equalization timeout | E023 | | — | Charge limit voltage | E006 |
| | | | | — | Max PV charge current | E001 |

`—` = Modbus only (not in the keypad menu). Keypad items without a documented register (21 equalize now, 29 split
phase, 32 RS485-2 mode, 33 BMS protocol, 34 hybrid output, 40 upgrade) are listed as *keypad only*. Output frequency,
output voltage and battery type are shown but can only be changed on the keypad.

The SOC settings [58]–[62] follow the newer SRNE register layout (E00F = discharge cut-off, E01D–E020), which matches
the manual's defaults. The older HF register sheet packs two SOC values into E00F; if the inverter reports such a
value (above 100), the SOC settings become read-only and the page says to use the keypad.

Ordering rules from the manual are enforced: [04] ≤ [14], [04] < [05], [35] ≤ [05], [05] ≤ charge limit, float ≤
boost ≤ charge limit ≤ over-voltage, [61] < [62], [59] < [60]. That way the inverter can't flap between sources or
get stuck on mains. The HF series has no time-of-use charge/discharge slots.

A write is refused, and nothing is sent to the inverter, unless all of these pass:

1. a PIN is configured (otherwise everything is read-only) and the PIN is correct; 5 wrong PINs in 10 minutes lock
   that client out for 10 minutes;
2. the value is valid for the setting (option, range, step);
3. battery voltages: an explicit confirmation (typed in the UI), the order float ≤ boost ≤ charge limit ≤
   over-voltage and discharge limit ≤ over-discharge < its return, and the **BMS guardrails**: per cell, charging
   voltages must stay 50 mV below the BMS over-voltage limit and discharge voltages 50 mV above its under-voltage
   limit (cell count and limits are read live from the JK BMS; if the BMS is offline these writes are refused).

Then the value is written, read back, and must match. HF writes use Modbus function 10H (write multiple), the only
write the HF protocol documents. Single-register writes (06H) to the battery settings were refused with
"permission denied" on an HF2430. If a firmware rejects 10H as unknown, Ray Vault falls back to 06H. Every change is logged as an `inverter_setting` event with
old → new and the client address; changes made on the inverter's own keypad show up as `settings_changed`.

## Automation rules

The **Rules** page runs inverter settings on a schedule. A rule has a time window and days, an optional start
condition and stop condition (battery SOC, battery voltage, solar power, load power or grid voltage), and the settings
to apply while it's active: output priority, charger priority, grid/max charge current and the SOC cut-offs. Battery
protection voltages are never automated. It runs inside the service (checked every 30 s) and uses the Pi's local
time, so set the Pi's timezone: `sudo timedatectl set-timezone Asia/Colombo && sudo systemctl restart ray-vault`.
The System page shows the Pi's clock, and the System and Rules pages warn when its timezone differs from the
browser's. Conditions on battery SOC use the BMS only (a reading up to 2 min old still counts). The inverter's SOC is
a voltage estimate that jumps when the load moves to mains, so a rule using it would switch itself off.

- **Starts** when the window is open and the start condition holds. **Ends** when the stop condition holds, the
  window ends (only if "Also stop when the window ends" is ticked), or after `max_minutes`. Then the previous values are
  put back. A rule that ran out of time doesn't start again in the same window.
- **New rules are dry runs:** they only log `rule_dry_run` events until you press Go live.
- **Anti-flap:** a rule stays on for at least 5 min and waits 10 min before starting again. Start and stop conditions
  can't overlap.
- **You win:** if you change a setting a rule is holding, the rule restores what it changed except that setting and
  steps back for the rest of its window. It never overwrites a value it didn't set.
- **No fights:** two rules never hold the same setting; the higher priority goes first, and the other waits.
- **Restarts and outages:** state is in SQLite, so an active rule is picked up after a restart. If the inverter is
  offline when a rule ends, the restore waits (`restoring`) and is retried.
- Every write goes through the same checks as manual changes and is logged as `inverter_setting … (by rule:Name)`.
  Rules can't write when the config has no control PIN, and creating, editing or deleting them needs the PIN.

Templates:

- **Evening reserve:** 17:00–19:00. If SOC < 50 %, set output UTI and charger SNU so mains charges the battery and
  carries the load. Stops at SOC ≥ 52 % or after 4 h, so a start at 18:55 can keep charging past 19:00.
- **SOC floor:** all day. If SOC < 20 %, set output UTI until SOC ≥ 35 %.

The SRNE only charges from mains while the load is on mains, so a grid-charging rule needs output UTI *and* charger
CUB or SNU.

## Using the JK app (pausing the BMS link)

The BMS accepts one Bluetooth connection at a time, and Ray Vault normally holds it. To use the JK app, open
**System → BMS Bluetooth** and pause the link for 15 min to 2 h (this needs the control PIN, from home or Tailscale).
Ray Vault disconnects, stops scanning and skips all link recovery. It reconnects by itself when the time is up, or
when you press **Resume now**. The pause survives a service restart or reboot. While paused, the BMS shows as
`paused` (not a fault in `/api/health`), readings and history are on hold, and rules with SOC conditions don't start.
Events: `ble_paused`, `ble_resumed`. API: `POST /api/bms/pause {"minutes": 30}` and `POST /api/bms/resume`, both
with the `X-Control-Pin` header (up to 720 min).

## Link recovery

**BMS (BLE)**, driven by the time since the last cell-data frame:

| Stalled for | Action | Event |
|---|---|---|
| 5 s | Re-send the cell-info request | `cell_info_rerequest` |
| 20 s | Disconnect, rescan, reconnect | `ble_timeout`, `ble_disconnected` |
| 2 min, then 4, 8 … (cap 30 min) | Power-cycle the Bluetooth adapter | `adapter_reset` |
| after 3 resets | Reset the Bluetooth chip: reload its driver (`hci_uart`/`btusb`) and restart bluetoothd, via the root oneshot `ray-vault-bt-reset.service` (started through polkit; the inverter keeps running) | `bt_chip_reset` |
| if the chip reset isn't available | Restart `bluetooth.service` only | `bluetoothd_restart` |
| `[bms] reboot_after_s` (off by default) | Reboot the Pi, at most once per that period | `host_reboot` |

The chip reset handles a wedged controller (adapter resets fail with `org.bluez.Error.Failed: Busy` and btmgmt
timeouts), which happens on the Pi 3's built-in Bluetooth after an under-voltage; restarting bluetoothd doesn't fix
it. By hand: `sudo systemctl start ray-vault-bt-reset`. Only if both the chip reset and the bluetoothd restart fail
does the service exit (code 75); systemd then restarts bluetoothd and the service.

**Inverter (RS485):** a failed poll is retried on the next tick; 3 failures in a row reopen the serial port
(`inverter_no_response`); a missing adapter (`inverter_port_missing`) is retried with backoff. Using the
`/dev/serial/by-id/` path means re-plugging the adapter just works.

## Remote access (Tailscale)

The dashboard is only on the home network. To use it away from home, put the Pi on
[Tailscale](https://tailscale.com), a private network of your own devices: nothing is opened on the router, and
only devices logged in to your account can reach the Pi. Don't port-forward 8080.

1. Deploy, then on the Pi run `sudo ./deploy/tailscale.sh` (in `~/ray-vault`). It installs Tailscale, prints a
   login link the first time, and serves the dashboard at `https://<pi>.<tailnet>.ts.net` via `tailscale serve`.
   If it asks you to enable HTTPS certificates, enable them in the admin console and run it again.
2. Install Tailscale on the iPhone and Mac and sign in with the same account. On the iPhone, turn on
   **VPN On Demand** so it connects by itself when you leave home Wi-Fi.
3. In the Tailscale admin console, disable key expiry for the Pi and turn on two-factor login for the account.
   Never turn on Funnel for the Pi (that makes it public; the script warns if it's on).

**Who can change settings.** `[control] allow_from` lists the addresses that may change inverter settings and rules
(with the PIN). The default is the home network's private ranges plus Tailscale's. Requests from anywhere else are
read-only even with the right PIN, and are refused before the PIN check, so they don't count towards the lockout.
Behind `tailscale serve` (a proxy on the Pi), the service takes the real device address from `X-Forwarded-For`,
which it only trusts from localhost. So the allowlist, the per-device PIN lockout and the audit log all see the
phone's Tailscale address. The dashboard shows which address it saw when it's read-only.

**Widgets** try the home address first (short timeout), then the Tailscale one:

- SwiftBar: set `RAYVAULT_REMOTE_URL` (next to `RAYVAULT_URL`) to `https://<pi>.<tailnet>.ts.net`. The menu shows
  "Reached via".
- Scriptable: set the widget parameter to both URLs, home first:
  `http://raspberryss.local:8080 https://<pi>.<tailnet>.ts.net`. The status line says "remote" when it used Tailscale.

## API

Interactive docs at `/docs`. Bad parameters return `400 {"error": "..."}`.

| Endpoint | |
|---|---|
| `GET /api/overview` | SOC, solar/load/grid/battery power, inverter state and priorities, both links (used by the widgets) |
| `GET /api/health` | `status` is `degraded` if any enabled device is stale or the DB isn't writable |
| `GET /api/system` | Pi health (CPU temp, under-voltage, CPU, memory, storage, WiFi) and both links |
| `GET /api/events?limit&from&to&source` | Newest first; `source` = `bms`, `inverter`, `system` or `rules` |
| `GET /api/bms/{current,settings,device,link}` | Latest BMS state (old `/api/current` etc. still work) |
| `GET /api/bms/history`, `/history/cells`, `/export.csv` | Downsampled series / per-cell series / raw CSV (≤ 31 days) |
| `GET /api/inverter/{current,device,link}` | Latest inverter state |
| `GET /api/inverter/settings` | All settings with values and schema (range, step, options, danger) |
| `POST /api/inverter/settings/{key}` | `{"value": …, "confirm": bool}` with header `X-Control-Pin` → `{key, old, new}` |
| `GET /api/inverter/history`, `/export.csv` | Same semantics as the BMS endpoints |
| `GET /api/rules` | Rules with live state, templates and the allowed actions/metrics |
| `POST /api/rules`, `PUT/DELETE /api/rules/{id}` | Create / replace / delete a rule (header `X-Control-Pin`); deleting an active rule restores first |

## Widgets

Both widgets read `/api/overview` (one small request) and keep showing the last values, marked offline, when the
Pi can't be reached.

**iPhone (Scriptable):** [widgets/scriptable-jkbms.js](widgets/scriptable-jkbms.js). Paste it into a new Scriptable
script, add a Scriptable widget and set its *Parameter* to your dashboard URL (or the home and Tailscale URLs,
separated by a space; see [Remote access](#remote-access-tailscale)).

| Size | Shows |
|---|---|
| Small | SOC with bar, battery flow, solar and load, status |
| Medium | Same, plus solar, load, grid voltage, inverter state and output priority, pack voltage/current |
| Lock screen (rectangular / circular) | SOC and battery flow, solar and load, inverter state / SOC only |

**Mac menu bar (SwiftBar):** [widgets/swiftbar/jkbms.10s.sh](widgets/swiftbar/jkbms.10s.sh). The menu bar shows SOC,
battery power and, while the panels produce, solar power (`SHOW_SOLAR=0` hides it). The dropdown lists battery,
solar, load, grid, the inverter state and both priorities, a *Battery details* submenu (cells, temperatures,
switches) and both links, with shortcuts to the dashboard and the inverter settings. Needs only `curl` and `jq`
(built into macOS 15+). Set `RAYVAULT_URL` (and optionally `RAYVAULT_REMOTE_URL`) at the top; the `10s` in the filename is the refresh
interval.

## Notes

- History buckets are aligned to epoch multiples (stable across refreshes); ranges are half-open `[from, to)`;
  ranges over 6 h read the 1-minute rollups. Retention never deletes raw rows that haven't been rolled up.
- `min_cell_index` / `max_cell_index` are 1-based, matching the JK app.
- BMS link liveness counts only cell-data frames: the BMS acknowledges every command, so counting any
  notification kept a dead data stream looking alive.
- The inverter reports battery current as + while discharging; Ray Vault flips it so + always means charging,
  matching the BMS.
- Database migrations are append-only (`ray_vault/core/store.py`); migration 2 added per-source settings, device
  info and events, and the inverter tables, keeping all existing BMS data.

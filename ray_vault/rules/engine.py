"""Runs the automation rules: every TICK_S it checks each rule and starts, ends or restores it.

Lifecycle of a rule (state persisted, so a restart picks up where it left off):

    idle --(window open, start condition true)--> active   (settings saved, rule's values written)
    active --(stop condition / window end / time limit / someone else changed a setting)--> restoring
    restoring --(saved values written back)--> idle         (retried every tick while the inverter is offline)

In dry-run a rule goes idle -> dry_run -> idle and only logs what it would do.

Safety: writes go through Controller.apply_trusted (same validation, read-back and audit as the dashboard, minus
the PIN); rules may only touch ACTION_KEYS; a setting changed by someone else is never overwritten on restore;
two rules never hold the same setting; min active / idle times stop a rule from flapping.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime

from ..core.clock import local_clock
from ..core.service import BackgroundWriter
from ..core.store import Store
from ..inverter.controls import ControlError, Controller
from .model import METRICS, Rule, RuleError, parse_rule
from .templates import TEMPLATES

log = logging.getLogger(__name__)

SOURCE = "rules"
TICK_S = 30
FIRST_TICK_S = 20  # give the devices time to connect after a start
MIN_ACTIVE_S = 300  # a stop condition only ends a rule after it has been active this long
MIN_IDLE_S = 600  # after a rule ends, it can't start again for this long
STALE_END_S = 600  # an active rule ends if the data its stop condition needs has been missing this long


def _same(a, b) -> bool:
    return a is not None and b is not None and abs(float(a) - float(b)) < 1e-6


@dataclass
class RuleState:
    status: str = "idle"  # idle | active | dry_run | restoring
    since: int | None = None  # when it became active (ms)
    window: str | None = None  # window key it started in
    applied: dict = field(default_factory=dict)  # setting -> value the rule wrote
    saved: dict = field(default_factory=dict)  # setting -> value before the rule
    done_window: str | None = None  # don't start again in this window
    last_end: int | None = None
    note: str | None = None  # what it's doing / waiting for, for the UI
    missing_since: int | None = None

    @classmethod
    def from_dict(cls, d: dict) -> RuleState:
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


class RulesEngine:
    def __init__(
        self,
        store: Store,
        writer: BackgroundWriter,
        controller: Controller,
        metrics: Callable[[], dict],
        clock: Callable[[], datetime] = datetime.now,
        tick_s: float = TICK_S,
    ) -> None:
        self.store = store
        self.writer = writer
        self.controller = controller
        self.metrics = metrics
        self.clock = clock
        self.tick_s = tick_s
        self.rules: dict[int, Rule] = {}
        self.states: dict[int, RuleState] = {}
        self.invalid: dict[int, str] = {}  # stored rules that no longer validate (e.g. profile changed)
        self._lock: asyncio.Lock | None = None
        self._lock_loop = None
        self.loaded = False

    @property
    def profile(self):
        return self.controller.driver.profile

    @property
    def driver(self):
        return self.controller.driver

    def _locked(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock, self._lock_loop = asyncio.Lock(), loop
        return self._lock

    # --- persistence ---

    def load(self) -> None:
        self.rules.clear()
        self.invalid.clear()
        for rule_id, data in self.store.rules():
            try:
                self.rules[rule_id] = parse_rule(data, self.profile, rule_id)
            except RuleError as e:
                self.invalid[rule_id] = str(e)
                log.error("rule %d is invalid and won't run: %s", rule_id, e)
        self.states = {rid: RuleState.from_dict(d) for rid, d in self.store.rule_states().items()}
        self.loaded = True

    async def _save_state(self, rule_id: int) -> None:
        st = self.states[rule_id]
        await asyncio.to_thread(self.store.set_rule_state, rule_id, asdict(st))

    def _event(self, type_: str, detail: str) -> None:
        log.info("rules: %s %s", type_, detail)
        self.writer.event(SOURCE, type_, detail)

    # --- helpers ---

    def _now_ms(self, now: datetime) -> int:
        return int(now.timestamp() * 1000)

    def _current(self, key: str):
        return self.driver.setting_value(self.profile.setting(key))

    def _fmt(self, key: str, value) -> str:
        spec = self.profile.setting(key)
        if spec.kind == "enum":
            label = dict(spec.options).get(int(value), str(value))
            return f"{spec.label} → {label}"
        return f"{spec.label} → {value:g} {spec.unit}".rstrip()

    def _why(self, rule: Rule, metrics: dict) -> str:
        c = rule.start_when
        if c is None:
            return f"window {rule.describe_window()}"
        label, unit = METRICS[c.metric]
        return f"{label} {metrics.get(c.metric)}{unit if unit == '%' else ' ' + unit} {c.op} {c.value:g}"

    def _conflict(self, rule: Rule) -> str | None:
        for other_id, st in self.states.items():
            if other_id == rule.id or st.status not in ("active", "restoring"):
                continue
            other = self.rules.get(other_id)
            shared = set(rule.actions) & set(st.applied or (other.actions if other else {}))
            if shared:
                name = other.name if other else f"rule {other_id}"
                return f"waiting: {name} controls {', '.join(sorted(shared))}"
        return None

    async def _note(self, rule: Rule, st: RuleState, note: str | None) -> None:
        if st.note != note:
            st.note = note
            await self._save_state(rule.id)

    # --- the loop ---

    async def run(self) -> None:
        if not self.loaded:
            await asyncio.to_thread(self.load)
        await asyncio.sleep(FIRST_TICK_S)
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("rules tick failed")
            await asyncio.sleep(self.tick_s)

    async def tick(self) -> None:
        async with self._locked():
            metrics = self.metrics()
            now = self.clock()
            for rule in sorted(self.rules.values(), key=lambda r: -r.priority):
                await self._step(rule, metrics, now)

    async def _step(self, rule: Rule, m: dict, now: datetime) -> None:
        st = self.states.setdefault(rule.id, RuleState())
        ts = self._now_ms(now)
        wkey = rule.window(now)

        if st.status == "restoring":
            await self._restore(rule, st)
            return
        if st.status in ("active", "dry_run"):
            reason, block = self._end_reason(rule, st, m, ts, wkey)
            if reason:
                await self._end(rule, st, reason, ts, block)
            return

        if not rule.enabled or wkey is None:
            await self._note(rule, st, None)
            return
        if st.done_window == wkey:
            return
        if st.last_end and ts - st.last_end < MIN_IDLE_S * 1000:
            return
        if rule.start_when is not None:
            holds = rule.start_when.holds(m)
            if holds is None:
                await self._note(rule, st, f"waiting: no fresh {METRICS[rule.start_when.metric][0].lower()} data")
                return
            if not holds:
                await self._note(rule, st, None)
                return
        if conflict := self._conflict(rule):
            await self._note(rule, st, conflict)
            return
        await self._start(rule, st, m, ts, wkey)

    def _end_reason(self, rule: Rule, st: RuleState, m: dict, ts: int, wkey: str | None) -> tuple[str | None, bool]:
        """(why the rule should end now, whether to stay off for the rest of this window)."""
        elapsed = ts - (st.since or ts)
        if not rule.enabled:
            return "rule disabled", False
        if elapsed >= rule.max_minutes * 60_000:
            return f"time limit of {rule.max_minutes} min reached", True
        if rule.stop_at_window_end and wkey != st.window:
            return "window ended", False
        if st.status == "active":
            changed = [k for k, v in st.applied.items() if (cur := self._current(k)) is not None and not _same(cur, v)]
            if changed:
                names = ", ".join(self.profile.setting(k).label for k in changed)
                return f"{names} changed by someone else; leaving it as they set it", True
        if rule.stop_when is not None:
            holds = rule.stop_when.holds(m)
            if holds is None:
                st.missing_since = st.missing_since or ts
                if ts - st.missing_since >= STALE_END_S * 1000:
                    return (
                        f"no fresh {METRICS[rule.stop_when.metric][0].lower()} data for {STALE_END_S // 60} min",
                        True,
                    )
                return None, False
            st.missing_since = None
            if holds and elapsed >= MIN_ACTIVE_S * 1000:
                return f"{rule.stop_when.text()} (now {m.get(rule.stop_when.metric)})", False
        return None, False

    async def _start(self, rule: Rule, st: RuleState, m: dict, ts: int, wkey: str) -> None:
        desc = "; ".join(self._fmt(k, v) for k, v in rule.actions.items())
        why = self._why(rule, m)
        if rule.dry_run:
            st.status, st.since, st.window, st.applied, st.saved = "dry_run", ts, wkey, {}, {}
            st.note = f"dry run: would set {desc}"
            self._event("rule_dry_run", f"{rule.name}: {why} → would set {desc}")
            await self._save_state(rule.id)
            return

        d = self.driver
        if d.state.link != "connected" or d.state.settings_ts is None:
            await self._note(rule, st, "waiting: inverter not connected")
            return
        saved = {k: self._current(k) for k in rule.actions}
        if any(v is None for v in saved.values()):
            await self._note(rule, st, "waiting: inverter settings not read yet")
            return

        applied: dict = {}
        try:
            for key, value in rule.actions.items():
                if _same(saved[key], value):
                    applied[key] = saved[key]
                    continue
                r = await self.controller.apply_trusted(key, value, client=f"rule:{rule.name}")
                applied[key] = r["new"]
        except ControlError as e:
            st.applied, st.saved = applied, saved
            self._event("rule_failed", f"{rule.name}: couldn't apply {desc}: {e}")
            await self._undo(rule, st)
            st.status, st.applied, st.saved, st.last_end = "idle", {}, {}, ts
            st.note = f"failed: {e}"
            await self._save_state(rule.id)
            return

        st.status, st.since, st.window, st.applied, st.saved = "active", ts, wkey, applied, saved
        st.missing_since, st.note = None, f"active: {desc}"
        self._event("rule_started", f"{rule.name}: {why} → {desc}")
        await self._save_state(rule.id)

    async def _end(self, rule: Rule, st: RuleState, reason: str, ts: int, block: bool) -> None:
        st.last_end = ts
        if block:
            st.done_window = st.window
        if st.status == "dry_run":
            self._event("rule_dry_run_ended", f"{rule.name}: {reason} → would put the previous settings back")
            st.status, st.note, st.since, st.missing_since = "idle", f"dry run ended: {reason}", None, None
            await self._save_state(rule.id)
            return
        self._event("rule_ended", f"{rule.name}: {reason}")
        st.status, st.note = "restoring", f"ended: {reason}"
        await self._save_state(rule.id)
        await self._restore(rule, st)

    async def _undo(self, rule: Rule, st: RuleState) -> list[str]:
        """Write the saved values back for settings that still hold what the rule set. Returns failures."""
        failed = []
        for key, applied in st.applied.items():
            original, current = st.saved.get(key), self._current(key)
            if current is None or original is None or not _same(current, applied) or _same(current, original):
                continue  # nothing to undo, or someone else changed it since: leave theirs
            try:
                await self.controller.apply_trusted(key, original, client=f"rule:{rule.name}")
            except ControlError as e:
                failed.append(f"{self.profile.setting(key).label}: {e}")
        return failed

    async def _restore(self, rule: Rule, st: RuleState) -> None:
        if self.driver.state.link != "connected":
            await self._note(rule, st, "restore pending: inverter not connected")
            return
        failed = await self._undo(rule, st)
        if failed:
            note = f"restore failed, retrying: {'; '.join(failed)}"
            if st.note != note:
                self._event("rule_restore_failed", f"{rule.name}: {'; '.join(failed)}")
            await self._note(rule, st, note)
            return
        restored = "; ".join(self._fmt(k, v) for k, v in st.saved.items() if not _same(v, st.applied.get(k)))
        if restored:
            self._event("rule_restored", f"{rule.name}: {restored}")
        st.status, st.applied, st.saved, st.since, st.missing_since = "idle", {}, {}, None, None
        await self._save_state(rule.id)

    # --- API ---

    def view(self, client: str | None = None) -> dict:
        now = self.clock()
        reason = self.controller.guard.read_only_reason(client)
        rules = []
        for rid, rule in sorted(self.rules.items()):
            st = self.states.get(rid, RuleState())
            rules.append({**rule.to_dict(), "window_open": rule.window(now) is not None, "state": asdict(st)})
        return {
            **local_clock(now),  # now, timezone, utc_offset_min
            "writable": reason is None,
            "read_only_reason": reason,
            "client": client,
            "rules": rules,
            "invalid": [{"id": rid, "error": err} for rid, err in self.invalid.items()],
            "templates": list(TEMPLATES),
            "metrics": [{"key": k, "label": label, "unit": unit} for k, (label, unit) in METRICS.items()],
            "actions": [self.profile.setting(k).describe(None) for k in _action_keys(self.profile)],
            "timing": {"tick_s": self.tick_s, "min_active_s": MIN_ACTIVE_S, "min_idle_s": MIN_IDLE_S},
        }

    async def create(self, data: dict) -> dict:
        rule = parse_rule(data, self.profile)
        async with self._locked():
            ts = self._now_ms(self.clock())
            rule.id = await asyncio.to_thread(self.store.insert_rule, rule.to_dict(), ts)
            self.rules[rule.id] = rule
            self._event("rule_created", f"{rule.name} ({'dry run' if rule.dry_run else 'live'})")
        return rule.to_dict()

    async def update(self, rule_id: int, data: dict) -> dict:
        new = parse_rule(data, self.profile, rule_id)
        async with self._locked():
            old = self._get(rule_id)
            st = self.states.get(rule_id)
            if st and st.status in ("active", "dry_run", "restoring"):
                if st.status == "restoring" or (st.status == "active" and old.actions != new.actions):
                    await self._finish_for_change(old, st, "rule edited")
                elif st.status == "active" and new.dry_run:
                    await self._finish_for_change(old, st, "switched to dry run")
                elif st.status == "dry_run" and not new.dry_run:
                    st.status, st.note, st.since = "idle", None, None  # start for real on the next tick
                    await self._save_state(rule_id)
            await asyncio.to_thread(self.store.update_rule, rule_id, new.to_dict(), self._now_ms(self.clock()))
            self.rules[rule_id] = new
            self.invalid.pop(rule_id, None)
            self._event("rule_updated", f"{new.name} ({'dry run' if new.dry_run else 'live'})")
        return new.to_dict()

    async def delete(self, rule_id: int) -> None:
        async with self._locked():
            rule = self.rules.get(rule_id)
            if rule is None and rule_id not in self.invalid:
                raise ControlError(f"no rule {rule_id}", 404)
            st = self.states.get(rule_id)
            if rule is not None and st and st.status in ("active", "restoring"):
                await self._finish_for_change(rule, st, "rule deleted")
            await asyncio.to_thread(self.store.delete_rule, rule_id)
            self.rules.pop(rule_id, None)
            self.invalid.pop(rule_id, None)
            self.states.pop(rule_id, None)
            self._event("rule_deleted", rule.name if rule else f"rule {rule_id}")

    def _get(self, rule_id: int) -> Rule:
        rule = self.rules.get(rule_id)
        if rule is None:
            raise ControlError(f"no rule {rule_id}", 404)
        return rule

    async def _finish_for_change(self, rule: Rule, st: RuleState, reason: str) -> None:
        """End an active rule and put its settings back before it's edited or deleted."""
        if st.status == "dry_run":
            st.status, st.since, st.note = "idle", None, None
            await self._save_state(rule.id)
            return
        if st.status == "active":
            self._event("rule_ended", f"{rule.name}: {reason}")
            st.status = "restoring"
        await self._restore(rule, st)
        if st.status != "idle":
            raise ControlError(
                f"{rule.name} is still holding inverter settings and couldn't put them back ({st.note}). "
                "Try again once the inverter is connected.",
                409,
            )
        st.last_end = self._now_ms(self.clock())
        await self._save_state(rule.id)


def _action_keys(profile) -> list[str]:
    from .model import ACTION_KEYS

    out = []
    for k in ACTION_KEYS:
        try:
            profile.setting(k)
            out.append(k)
        except KeyError:
            pass
    return out

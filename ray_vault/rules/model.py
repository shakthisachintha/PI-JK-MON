"""Automation rules: what a rule is, how it's validated, and when its time window is open.

A rule says: during a time window (on some days), when a start condition holds, set some inverter settings;
when a stop condition holds (or the window ends, or a time limit passes), put the previous values back.
Pure module (no I/O), so it's easy to test.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta

from ..inverter.controls import ControlError, validate_value
from ..inverter.registers import Profile

# Values a condition can test, from the live data (None when that data is stale).
METRICS = {
    "soc": ("Battery SOC", "%"),
    "battery_voltage": ("Battery voltage", "V"),
    "pv_power": ("Solar power", "W"),
    "load_power": ("Load power", "W"),
    "grid_voltage": ("Grid voltage", "V"),
}
OPS = {"<": lambda a, b: a < b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, ">=": lambda a, b: a >= b}

# Settings a rule may change: operational ones only. Battery protection voltages are never automated.
ACTION_KEYS = (
    "output_priority",
    "charge_priority",
    "grid_charge_current",
    "max_charge_current",
    "charge_cutoff_soc",
    "discharge_cutoff_soc",
)

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MAX_NAME = 60
_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class RuleError(ControlError):
    """An invalid rule; maps to HTTP 400."""


@dataclass
class Condition:
    metric: str
    op: str
    value: float

    def holds(self, metrics: dict) -> bool | None:
        """True/False, or None when the metric isn't available (stale or unknown)."""
        v = metrics.get(self.metric)
        return None if v is None else OPS[self.op](v, self.value)

    def text(self) -> str:
        label, unit = METRICS[self.metric]
        return f"{label} {self.op} {self.value:g}{' ' + unit if unit != '%' else unit}"


@dataclass
class Rule:
    name: str
    window_start: str  # "HH:MM" local time
    window_end: str  # "HH:MM"; equal to window_start = all day; earlier = crosses midnight
    actions: dict[str, float]
    days: list[int] = field(default_factory=lambda: list(range(7)))  # 0 = Monday
    start_when: Condition | None = None
    stop_when: Condition | None = None
    stop_at_window_end: bool = False
    max_minutes: int = 240  # safety cap: the rule always ends after this long
    enabled: bool = True
    dry_run: bool = True  # only log what it would do
    priority: int = 0  # when two rules want the same setting, the higher one wins
    id: int | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    # --- time window ---

    def window(self, now: datetime) -> str | None:
        """The key ("YYYY-MM-DD" of the day it opened) of the window open at `now`, or None if closed."""
        t = now.strftime("%H:%M")
        today, yesterday = now.date(), (now - timedelta(days=1)).date()
        s, e = self.window_start, self.window_end
        if s == e:
            return today.isoformat() if today.weekday() in self.days else None
        if s < e:
            return today.isoformat() if s <= t < e and today.weekday() in self.days else None
        if t >= s and today.weekday() in self.days:  # crosses midnight: the evening part
            return today.isoformat()
        if t < e and yesterday.weekday() in self.days:  # … and the morning part belongs to yesterday's window
            return yesterday.isoformat()
        return None

    def describe_window(self) -> str:
        days = "every day" if len(self.days) == 7 else ", ".join(DAYS[d] for d in sorted(self.days))
        span = "all day" if self.window_start == self.window_end else f"{self.window_start}–{self.window_end}"
        return f"{days}, {span}"


def _condition(data, name: str) -> Condition | None:
    if data is None:
        return None
    if not isinstance(data, dict):
        raise RuleError(f"{name}: expected {{metric, op, value}}")
    metric, op, value = data.get("metric"), data.get("op"), data.get("value")
    if metric not in METRICS:
        raise RuleError(f"{name}: metric must be one of {', '.join(METRICS)}")
    if op not in OPS:
        raise RuleError(f"{name}: op must be one of {', '.join(OPS)}")
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise RuleError(f"{name}: value must be a number")
    if metric == "soc" and not 0 <= value <= 100:
        raise RuleError(f"{name}: SOC must be between 0 and 100")
    return Condition(metric, op, float(value))


def _overlap(a: Condition, b: Condition) -> float | None:
    """A value at which both conditions hold (they'd flap), or None."""
    if a.metric != b.metric:
        return None
    lo, hi = sorted((a.value, b.value))
    for x in (lo - 1, lo, (lo + hi) / 2, hi, hi + 1):
        if OPS[a.op](x, a.value) and OPS[b.op](x, b.value):
            return x
    return None


def parse_rule(data: dict, profile: Profile, rule_id: int | None = None) -> Rule:
    """Validate rule JSON from the API. Raises RuleError with a readable message."""
    if not isinstance(data, dict):
        raise RuleError("expected a JSON object")
    name = str(data.get("name") or "").strip()
    if not name or len(name) > MAX_NAME:
        raise RuleError(f"name is required (at most {MAX_NAME} characters)")
    ws, we = data.get("window_start"), data.get("window_end")
    for label, t in (("window_start", ws), ("window_end", we)):
        if not isinstance(t, str) or not _TIME.match(t):
            raise RuleError(f"{label} must be a time like 17:00")
    days = data.get("days", list(range(7)))
    if not isinstance(days, list) or not days or any(d not in range(7) for d in days):
        raise RuleError("days must list at least one day, 0 (Monday) to 6 (Sunday)")

    raw_actions = data.get("actions")
    if not isinstance(raw_actions, dict) or not raw_actions:
        raise RuleError("a rule needs at least one action")
    actions: dict[str, float] = {}
    for key, value in raw_actions.items():
        if key not in ACTION_KEYS:
            raise RuleError(f"rules can't change {key}; allowed: {', '.join(ACTION_KEYS)}")
        try:
            spec = profile.setting(key)
        except KeyError:
            raise RuleError(f"this inverter has no setting {key}") from None
        try:
            actions[key] = validate_value(spec, value)
        except RuleError:
            raise
        except ControlError as e:
            raise RuleError(str(e)) from None

    start = _condition(data.get("start_when"), "start_when")
    stop = _condition(data.get("stop_when"), "stop_when")
    if start and stop and (x := _overlap(start, stop)) is not None:
        raise RuleError(
            f"start ({start.text()}) and stop ({stop.text()}) are both true at {x:g}: the rule would switch on "
            "and off repeatedly. Leave a gap between them."
        )
    max_minutes = data.get("max_minutes", 240)
    if isinstance(max_minutes, bool) or not isinstance(max_minutes, int) or not 5 <= max_minutes <= 1440:
        raise RuleError("max_minutes must be a whole number from 5 to 1440")
    priority = data.get("priority", 0)
    if isinstance(priority, bool) or not isinstance(priority, int):
        raise RuleError("priority must be a whole number")
    flags = {}
    for k, default in (("stop_at_window_end", False), ("enabled", True), ("dry_run", True)):
        v = data.get(k, default)
        if not isinstance(v, bool):
            raise RuleError(f"{k} must be true or false")
        flags[k] = v
    return Rule(
        name=name,
        window_start=ws,
        window_end=we,
        actions=actions,
        days=sorted(set(days)),
        start_when=start,
        stop_when=stop,
        max_minutes=max_minutes,
        priority=priority,
        id=rule_id,
        **flags,
    )


def rule_from_store(rule_id: int, data: dict, profile: Profile) -> Rule:
    return parse_rule(data, profile, rule_id)

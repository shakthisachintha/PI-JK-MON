"""Ready-made rules the dashboard offers as starting points. They start in dry-run."""

from __future__ import annotations

TEMPLATES = (
    {
        "id": "evening_reserve",
        "title": "Evening reserve",
        "summary": "Between 17:00 and 19:00, if the battery is below 50 %, charge it from the grid up to 52 %.",
        "rule": {
            "name": "Evening reserve",
            "window_start": "17:00",
            "window_end": "19:00",
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start_when": {"metric": "soc", "op": "<", "value": 50},
            "stop_when": {"metric": "soc", "op": ">=", "value": 52},
            "stop_at_window_end": False,
            "max_minutes": 240,
            # Mains only charges while the load runs on mains, so both settings change ([01] and [06]).
            "actions": {"output_priority": 1, "charge_priority": 2},
            "priority": 10,
            "enabled": True,
            "dry_run": True,
        },
    },
    {
        "id": "soc_floor",
        "title": "SOC floor",
        "summary": "Any time the battery drops below 20 %, run the load from the grid until it's back at 35 %.",
        "rule": {
            "name": "SOC floor",
            "window_start": "00:00",
            "window_end": "00:00",
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start_when": {"metric": "soc", "op": "<", "value": 20},
            "stop_when": {"metric": "soc", "op": ">=", "value": 35},
            "stop_at_window_end": False,
            "max_minutes": 720,
            "actions": {"output_priority": 1},
            "priority": 20,
            "enabled": True,
            "dry_run": True,
        },
    },
)

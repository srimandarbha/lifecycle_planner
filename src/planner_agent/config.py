"""Configuration, regional maintenance windows, and compatibility rules."""

from __future__ import annotations

import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo

DATABASE_URL: str = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://postgres:postgres@localhost:5432/planner",
)

ADMIN_USERNAME: str = os.getenv("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD: str = os.getenv("ADMIN_PASSWORD", "admin")

IST_TZ = ZoneInfo("Asia/Kolkata")
UTC_TZ = ZoneInfo("UTC")


@dataclass(frozen=True)
class RegionalWindow:
    """Preferred maintenance window expressed in IST hours (start_hour_ist, duration_hours)."""

    region: str
    default_tz: str
    start_hour_ist: int
    duration_hours: int
    description: str


# HK / India / Singapore / APAC -> post 8 PM IST (20:00 IST)
# UK / US / Mexico -> India morning hours (07:00 IST)
REGIONAL_WINDOWS: dict[str, RegionalWindow] = {
    "APAC": RegionalWindow(
        region="APAC",
        default_tz="Asia/Kolkata",
        start_hour_ist=20,
        duration_hours=4,
        description="APAC (IN/HK/SG) scheduled post 8:00 PM IST",
    ),
    "EMEA": RegionalWindow(
        region="EMEA",
        default_tz="Europe/London",
        start_hour_ist=7,
        duration_hours=4,
        description="EMEA (UK) scheduled in India morning hours (07:00-11:00 IST)",
    ),
    "AMER": RegionalWindow(
        region="AMER",
        default_tz="America/New_York",
        start_hour_ist=7,
        duration_hours=4,
        description="AMER (US/MX) scheduled in India morning hours (07:00-11:00 IST)",
    ),
}

# Components/change types that should NOT be mixed in the same maintenance window on a cluster
INCOMPATIBLE_PAIRS: set[frozenset[str]] = {
    frozenset({"k8s-control-plane", "metallb"}),
    frozenset({"k8s-control-plane", "ingress-nginx"}),
    frozenset({"upgrade", "metallb"}),
    frozenset({"upgrade", "wiz-operator"}),
}

# Shift definitions (in IST hours) for the 4-engineer team
SHIFT_DEFINITIONS: dict[str, dict[str, tuple[int, int]]] = {
    "general": {
        "general": (9, 18),  # 09:00 - 18:00 IST
    },
    "3_shifts": {
        "shift_1": (6, 14),   # 06:00 - 14:00 IST (covers AMER/EMEA morning IST)
        "shift_2": (14, 22),  # 14:00 - 22:00 IST (covers APAC start post 8 PM IST)
        "shift_3": (22, 6),   # 22:00 - 06:00 IST (overnight APAC & handoff)
    },
}

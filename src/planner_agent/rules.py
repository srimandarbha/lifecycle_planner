"""Deterministic scheduling, timezone, freeze, VM-pair, mixing, and shift coverage rules."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from planner_agent.config import (
    INCOMPATIBLE_PAIRS,
    IST_TZ,
    REGIONAL_WINDOWS,
    SHIFT_DEFINITIONS,
)
from planner_agent.models import (
    ChangeRequest,
    Cluster,
    EngineerRoster,
    FreezeWindow,
    MigrationWindow,
    PlannedChange,
)


def ensure_utc(dt: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_timezone_iso(dt_utc: datetime, tz_name: str) -> str:
    """Convert a UTC datetime to the viewer's IANA timezone ISO-8601 string."""
    tz = ZoneInfo(tz_name)
    return ensure_utc(dt_utc).astimezone(tz).isoformat()


def compute_regional_window_utc(region: str, day_ist: date) -> tuple[datetime, datetime]:
    """Return (start_utc, end_utc) for a region's preferred maintenance window on an IST date.

    - APAC (HK/IN/SG): post 8:00 PM IST (20:00-00:00 IST)
    - EMEA (UK) & AMER (US/MX): India morning hours (07:00-11:00 IST)
    """
    rw = REGIONAL_WINDOWS.get(region, REGIONAL_WINDOWS["APAC"])
    start_ist = datetime.combine(day_ist, time(hour=rw.start_hour_ist, minute=0), tzinfo=IST_TZ)
    end_ist = start_ist + timedelta(hours=rw.duration_hours)
    return start_ist.astimezone(timezone.utc), end_ist.astimezone(timezone.utc)


def windows_overlap(s1: datetime, e1: datetime, s2: datetime, e2: datetime) -> bool:
    """Return True if two [start, end) intervals overlap."""
    return ensure_utc(s1) < ensure_utc(e2) and ensure_utc(s2) < ensure_utc(e1)


def check_regional_off_time(
    cluster: Cluster,
    start_utc: datetime,
    end_utc: datetime,
) -> list[dict[str, Any]]:
    """Block maintenance if the window falls in the region's off-time (outside its allowed IST window)."""
    rw = REGIONAL_WINDOWS.get(cluster.region)
    if not rw:
        return []
    s_utc = ensure_utc(start_utc)
    e_utc = ensure_utc(end_utc)
    s_ist = s_utc.astimezone(IST_TZ)
    e_ist = e_utc.astimezone(IST_TZ)
    win_start, win_end = compute_regional_window_utc(cluster.region, s_ist.date())
    if s_utc >= win_start and e_utc <= win_end and e_utc > s_utc:
        return []
    end_hour = (rw.start_hour_ist + rw.duration_hours) % 24
    return [
        {
            "code": "regional_off_time",
            "severity": "blocking",
            "message": (
                f"Window {s_ist.strftime('%Y-%m-%d %H:%M')}-{e_ist.strftime('%H:%M')} IST "
                f"falls in {cluster.region} off-time "
                f"(allowed: {rw.start_hour_ist:02d}:00-{end_hour:02d}:00 IST)."
            ),
        }
    ]


def check_migration_conflicts(
    cluster: Cluster,
    start_utc: datetime,
    end_utc: datetime,
    migrations: list[MigrationWindow],
) -> list[dict[str, Any]]:
    """Block maintenance if a VMware-to-OpenShift Virtualization migration is active on the cluster."""
    warnings: list[dict[str, Any]] = []
    for mw in migrations:
        if mw.status in ("completed", "cancelled"):
            continue
        if mw.cluster_name != cluster.name:
            continue
        if windows_overlap(start_utc, end_utc, mw.start_utc, mw.end_utc):
            workload = mw.workload_name or "VM workload"
            warnings.append(
                {
                    "code": "vm_migration_active",
                    "severity": "blocking",
                    "message": (
                        f"Blocked: {mw.source_platform} to {mw.target_platform} migration "
                        f"({workload}) active on {cluster.name} "
                        f"({ensure_utc(mw.start_utc).isoformat()} - {ensure_utc(mw.end_utc).isoformat()})."
                    ),
                }
            )
    return warnings


def check_freeze_conflicts(
    cluster: Cluster,
    start_utc: datetime,
    end_utc: datetime,
    freezes: list[FreezeWindow],
    exceptional_approval: bool,
) -> list[dict[str, Any]]:
    """Check if a proposed window hits Embargo, Service Protection, or Heightened Awareness."""
    warnings: list[dict[str, Any]] = []
    for fw in freezes:
        applies = (
            fw.scope == "global"
            or (fw.scope == "region" and fw.region == cluster.region)
            or (fw.scope == "cluster" and fw.cluster_name == cluster.name)
        )
        if not applies:
            continue
        if windows_overlap(start_utc, end_utc, fw.start_utc, fw.end_utc):
            severity = "warning" if exceptional_approval else "blocking"
            msg = (
                f"{fw.freeze_type.replace('_', ' ').title()} window active ({fw.reason}). "
                + (
                    "Proceeding with Exceptional Approval."
                    if exceptional_approval
                    else "Blocked: requires Exceptional Approval."
                )
            )
            warnings.append(
                {
                    "code": f"freeze_{fw.freeze_type}",
                    "severity": severity,
                    "message": msg,
                }
            )
    return warnings


def check_vm_pair_conflict(
    cluster: Cluster,
    start_utc: datetime,
    end_utc: datetime,
    all_plans: list[PlannedChange],
    clusters_by_name: dict[str, Cluster],
    change_request_id: int | None = None,
) -> list[dict[str, Any]]:
    """Enforce active/passive VM coordination: never patch both in overlapping windows,
    and warn if active is scheduled before passive (VMs are not GitOps-managed)."""
    warnings: list[dict[str, Any]] = []
    if cluster.vm_role == "none" or not cluster.vm_pair_cluster:
        return warnings

    pair_cluster = clusters_by_name.get(cluster.vm_pair_cluster)
    if not pair_cluster:
        return warnings

    if not cluster.vm_gitops_managed:
        warnings.append(
            {
                "code": "vm_manual_drain_required",
                "severity": "info",
                "message": (
                    f"Cluster hosts {cluster.vm_role.upper()} VM workload (not GitOps-managed). "
                    f"Coordinate VM drain/failover with paired cluster {pair_cluster.name}."
                ),
            }
        )

    for other in all_plans:
        if other.cluster_name != pair_cluster.name or other.plan_status == "cancelled":
            continue
        if change_request_id is not None and other.change_request_id != change_request_id:
            continue
        if windows_overlap(start_utc, end_utc, other.scheduled_start_utc, other.scheduled_end_utc):
            warnings.append(
                {
                    "code": "vm_pair_overlap",
                    "severity": "blocking",
                    "message": (
                        f"Overlaps with paired {pair_cluster.vm_role.upper()} VM cluster "
                        f"{pair_cluster.name} ({other.chg_number})."
                    ),
                }
            )
        elif cluster.vm_role == "active" and ensure_utc(start_utc) < ensure_utc(other.scheduled_start_utc):
            warnings.append(
                {
                    "code": "vm_active_before_passive",
                    "severity": "warning",
                    "message": (
                        f"ACTIVE VM cluster {cluster.name} scheduled before PASSIVE pair "
                        f"{pair_cluster.name}. Recommend patching passive first."
                    ),
                }
            )
    return warnings


def is_incompatible(comp_a: str, type_a: str, comp_b: str, type_b: str, custom_incompat: list[str]) -> bool:
    """Return True if two changes on the same cluster/window risk breaking changes."""
    if comp_b in custom_incompat or type_b in custom_incompat:
        return True
    tokens_a = {comp_a, type_a}
    tokens_b = {comp_b, type_b}
    for a in tokens_a:
        for b in tokens_b:
            if frozenset({a, b}) in INCOMPATIBLE_PAIRS:
                return True
    return False


def check_mixing_conflicts(
    cluster_name: str,
    start_utc: datetime,
    end_utc: datetime,
    component: str,
    change_type: str,
    incompatible_with: list[str],
    existing_plans: list[PlannedChange],
    requests_by_id: dict[int, ChangeRequest],
    exclude_plan_id: int | None = None,
) -> list[dict[str, Any]]:
    """Detect same-cluster overlapping plans or breaking-change component mixing."""
    warnings: list[dict[str, Any]] = []
    buffer_start = ensure_utc(start_utc) - timedelta(hours=2)
    buffer_end = ensure_utc(end_utc) + timedelta(hours=2)

    for other in existing_plans:
        if exclude_plan_id is not None and other.id == exclude_plan_id:
            continue
        if other.cluster_name != cluster_name or other.plan_status == "cancelled":
            continue
        if not windows_overlap(buffer_start, buffer_end, other.scheduled_start_utc, other.scheduled_end_utc):
            continue

        other_req = requests_by_id.get(other.change_request_id)
        other_comp = other_req.component if other_req else "unknown"
        other_type = other_req.change_type if other_req else "unknown"

        if is_incompatible(component, change_type, other_comp, other_type, incompatible_with):
            warnings.append(
                {
                    "code": "breaking_change_mix",
                    "severity": "blocking",
                    "message": (
                        f"Breaking-change risk mixing {component} ({change_type}) with "
                        f"{other_comp} ({other_type}) in {other.chg_number} on {cluster_name}."
                    ),
                }
            )
        else:
            warnings.append(
                {
                    "code": "same_cluster_overlap",
                    "severity": "warning",
                    "message": (
                        f"Shares maintenance window with {other.chg_number} ({other_comp}) on {cluster_name}."
                    ),
                }
            )
    return warnings


def shift_for_ist_hour(hour_ist: int, shift_mode: str) -> str:
    """Map an IST hour (0-23) to a shift slot in general or 3_shifts mode."""
    if shift_mode == "general":
        return "general"
    if 6 <= hour_ist < 14:
        return "shift_1"
    if 14 <= hour_ist < 22:
        return "shift_2"
    return "shift_3"


def evaluate_shift_coverage(
    roster: list[EngineerRoster],
    shift_mode: str,
) -> dict[str, Any]:
    """Analyze whether the 4-engineer team covers APAC (post 8 PM IST) and AMER/EMEA (morning IST)."""
    shifts = SHIFT_DEFINITIONS.get(shift_mode, SHIFT_DEFINITIONS["general"])
    by_slot: dict[str, list[str]] = {slot: [] for slot in shifts}
    for eng in roster:
        slot = eng.assigned_shift if eng.assigned_shift in by_slot else next(iter(by_slot))
        by_slot[slot].append(eng.name)

    gaps: list[str] = []
    if shift_mode == "general":
        gaps.append(
            "General shift (09:00-18:00 IST) leaves APAC post-8 PM IST (20:00-00:00 IST) "
            "and AMER/EMEA early morning (07:00-09:00 IST) without dedicated shift coverage."
        )
    else:
        for slot, members in by_slot.items():
            if not members:
                gaps.append(f"No engineer assigned to {slot} in 3-shift mode.")

    total_capacity_per_window = sum(e.max_concurrent_clusters for e in roster)
    return {
        "shift_mode": shift_mode,
        "total_engineers": len(roster),
        "shifts": {
            slot: {
                "hours_ist": f"{hours[0]:02d}:00-{hours[1]:02d}:00 IST",
                "engineers": by_slot[slot],
                "count": len(by_slot[slot]),
            }
            for slot, hours in shifts.items()
        },
        "total_concurrent_capacity": total_capacity_per_window,
        "coverage_gaps": gaps,
    }


def assign_engineer_for_window(
    start_utc: datetime,
    roster: list[EngineerRoster],
    shift_mode: str,
    load_counter: dict[tuple[str, str], int],
) -> tuple[str | None, str, list[dict[str, Any]]]:
    """Pick an engineer for the window's IST hour and emit a warning if uncovered or overloaded."""
    warnings: list[dict[str, Any]] = []
    start_ist = ensure_utc(start_utc).astimezone(IST_TZ)
    slot = shift_for_ist_hour(start_ist.hour, shift_mode)
    day_key = start_ist.date().isoformat()

    candidates = [
        e
        for e in roster
        if (e.assigned_shift == slot if shift_mode == "3_shifts" else True)
        and day_key not in (e.unavailable_dates or [])
    ]
    if shift_mode == "general" and (start_ist.hour >= 18 or start_ist.hour < 9):
        warnings.append(
            {
                "code": "outside_general_shift",
                "severity": "warning",
                "message": (
                    f"Scheduled at {start_ist.strftime('%H:%M')} IST, outside General Shift "
                    "(09:00-18:00 IST). Consider switching to 3-shifts mode."
                ),
            }
        )

    if not candidates:
        warnings.append(
            {
                "code": "no_engineer_in_shift",
                "severity": "warning",
                "message": f"No engineer assigned to {slot} for {start_ist.strftime('%Y-%m-%d %H:%M IST')}.",
            }
        )
        return None, slot, warnings

    # Least-loaded engineer for that day
    chosen = min(candidates, key=lambda e: load_counter.get((day_key, e.name), 0))
    current_load = load_counter.get((day_key, chosen.name), 0)
    if current_load >= chosen.max_concurrent_clusters:
        warnings.append(
            {
                "code": "engineer_capacity_exceeded",
                "severity": "warning",
                "message": (
                    f"{chosen.name} has {current_load + 1} clusters on {day_key} "
                    f"(max {chosen.max_concurrent_clusters})."
                ),
            }
        )
    load_counter[(day_key, chosen.name)] = current_load + 1
    return chosen.name, slot, warnings


def evaluate_plan_warnings(
    plan: PlannedChange,
    cluster: Cluster,
    req: ChangeRequest,
    freezes: list[FreezeWindow],
    all_plans: list[PlannedChange],
    clusters_by_name: dict[str, Cluster],
    requests_by_id: dict[int, ChangeRequest],
    roster: list[EngineerRoster],
    shift_mode: str,
    migrations: list[MigrationWindow] | None = None,
) -> list[dict[str, Any]]:
    """Re-evaluate all deterministic warnings for a plan (used for human-locked plans too)."""
    warnings: list[dict[str, Any]] = []
    warnings.extend(
        check_regional_off_time(
            cluster,
            plan.scheduled_start_utc,
            plan.scheduled_end_utc,
        )
    )
    if migrations:
        warnings.extend(
            check_migration_conflicts(
                cluster,
                plan.scheduled_start_utc,
                plan.scheduled_end_utc,
                migrations,
            )
        )
    warnings.extend(
        check_freeze_conflicts(
            cluster,
            plan.scheduled_start_utc,
            plan.scheduled_end_utc,
            freezes,
            req.exceptional_approval,
        )
    )
    warnings.extend(
        check_vm_pair_conflict(
            cluster,
            plan.scheduled_start_utc,
            plan.scheduled_end_utc,
            all_plans,
            clusters_by_name,
            change_request_id=req.id,
        )
    )
    warnings.extend(
        check_mixing_conflicts(
            cluster.name,
            plan.scheduled_start_utc,
            plan.scheduled_end_utc,
            req.component,
            req.change_type,
            req.incompatible_with,
            all_plans,
            requests_by_id,
            exclude_plan_id=plan.id,
        )
    )
    if req.deadline_utc and ensure_utc(plan.scheduled_end_utc) > ensure_utc(req.deadline_utc):
        warnings.append(
            {
                "code": "deadline_missed",
                "severity": "blocking",
                "message": f"Scheduled end exceeds deadline {ensure_utc(req.deadline_utc).isoformat()}.",
            }
        )
    start_ist = ensure_utc(plan.scheduled_start_utc).astimezone(IST_TZ)
    if shift_mode == "general" and (start_ist.hour >= 18 or start_ist.hour < 9):
        warnings.append(
            {
                "code": "outside_general_shift",
                "severity": "warning",
                "message": (
                    f"Scheduled at {start_ist.strftime('%H:%M')} IST, outside General Shift "
                    "(09:00-18:00 IST)."
                ),
            }
        )
    if not roster:
        warnings.append(
            {
                "code": "no_roster",
                "severity": "warning",
                "message": "No engineers in roster.",
            }
        )
    return warnings

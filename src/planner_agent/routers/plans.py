"""Calendar, plan editing/postponement, and Snowbridge webhook endpoints."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from planner_agent.config import IST_TZ
from planner_agent.db import get_db
from planner_agent.deps import require_admin
from planner_agent.models import (
    ChangeRequest,
    Cluster,
    EngineerRoster,
    FreezeWindow,
    MigrationWindow,
    PlannedChange,
    PlannerMemory,
    SnowbridgeEvent,
)
from planner_agent.rules import (
    assign_engineer_for_window,
    check_freeze_conflicts,
    check_migration_conflicts,
    check_mixing_conflicts,
    check_vm_pair_conflict,
    compute_regional_window_utc,
    ensure_utc,
    evaluate_plan_warnings,
    to_timezone_iso,
)
from planner_agent.schemas import (
    PlanPatchRequest,
    PostponeDayRequest,
    PostponePlanRequest,
    SnowbridgeWebhookRequest,
)

router = APIRouter(tags=["plans"])


@router.get("/api/calendar")
def get_calendar(
    timezone_name: str = Query("Asia/Kolkata", alias="timezone"),
    region: str | None = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        ZoneInfo(timezone_name)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid timezone: {timezone_name}") from exc

    plans = list(db.scalars(select(PlannedChange).order_by(PlannedChange.scheduled_start_utc)).all())
    clusters = {c.id: c for c in db.scalars(select(Cluster)).all()}
    reqs = {r.id: r for r in db.scalars(select(ChangeRequest)).all()}

    events: list[dict[str, Any]] = []
    for p in plans:
        if region and p.region != region:
            continue
        c = clusters.get(p.cluster_id)
        r = reqs.get(p.change_request_id)
        events.append(
            {
                "id": p.id,
                "change_request_id": p.change_request_id,
                "chg_number": p.chg_number,
                "snow_status": p.snow_status,
                "plan_status": p.plan_status,
                "cluster_name": p.cluster_name,
                "region": p.region,
                "cluster_timezone": c.timezone if c else "UTC",
                "vm_role": c.vm_role if c else "none",
                "vm_pair_cluster": c.vm_pair_cluster if c else None,
                "title": r.title if r else p.chg_number,
                "change_type": r.change_type if r else "adhoc",
                "component": r.component if r else "unknown",
                "release_tag": r.release_tag if r else "",
                "mcp_rollout_expected": r.mcp_rollout_expected if r else None,
                "mcp_rollout_reason": r.mcp_rollout_reason if r else None,
                "scheduled_start_utc": ensure_utc(p.scheduled_start_utc).isoformat(),
                "scheduled_end_utc": ensure_utc(p.scheduled_end_utc).isoformat(),
                "deadline_utc": ensure_utc(r.deadline_utc).isoformat() if (r and r.deadline_utc) else None,
                "start_local": to_timezone_iso(p.scheduled_start_utc, timezone_name),
                "end_local": to_timezone_iso(p.scheduled_end_utc, timezone_name),
                "start_ist": to_timezone_iso(p.scheduled_start_utc, "Asia/Kolkata"),
                "end_ist": to_timezone_iso(p.scheduled_end_utc, "Asia/Kolkata"),
                "assigned_engineer": p.assigned_engineer,
                "shift_slot": p.shift_slot,
                "human_locked": p.human_locked,
                "human_notes": p.human_notes,
                "warnings": p.warnings or [],
                "ai_rationale": p.ai_rationale,
            }
        )
    return {"viewer_timezone": timezone_name, "count": len(events), "events": events}


@router.patch("/api/plans/{plan_id}")
def patch_plan(
    plan_id: int,
    payload: PlanPatchRequest,
    db: Session = Depends(get_db),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    """Human edit on the Calendar UI: locks schedule and evaluates deterministic warnings."""
    plan = db.get(PlannedChange, plan_id)
    if not plan:
        raise HTTPException(status_code=404, detail="PlannedChange not found")

    if payload.scheduled_start_utc is not None:
        plan.scheduled_start_utc = ensure_utc(payload.scheduled_start_utc)
    if payload.scheduled_end_utc is not None:
        plan.scheduled_end_utc = ensure_utc(payload.scheduled_end_utc)
    if payload.assigned_engineer is not None:
        plan.assigned_engineer = payload.assigned_engineer
    if payload.human_notes is not None:
        plan.human_notes = payload.human_notes
    plan.human_locked = payload.human_locked

    cluster = db.get(Cluster, plan.cluster_id)
    req = db.get(ChangeRequest, plan.change_request_id)
    freezes = list(db.scalars(select(FreezeWindow)).all())
    migrations = list(db.scalars(select(MigrationWindow)).all())
    all_plans = list(db.scalars(select(PlannedChange)).all())
    clusters_by_name = {c.name: c for c in db.scalars(select(Cluster)).all()}
    requests_by_id = {r.id: r for r in db.scalars(select(ChangeRequest)).all()}
    roster = list(db.scalars(select(EngineerRoster)).all())
    shift_mode = roster[0].shift_mode if roster else "general"

    if cluster and req:
        warnings = evaluate_plan_warnings(
            plan,
            cluster,
            req,
            freezes,
            all_plans,
            clusters_by_name,
            requests_by_id,
            roster,
            shift_mode,
            migrations=migrations,
        )
        plan.warnings = warnings
        plan.plan_status = "warning" if warnings else "planned"

    db.add(
        PlannerMemory(
            memory_type="human_override_pattern",
            scope=plan.cluster_name,
            summary=f"Human locked {plan.chg_number} on {plan.cluster_name}; {len(plan.warnings)} warnings.",
            payload_json={"plan_id": plan.id, "chg_number": plan.chg_number},
        )
    )
    db.commit()
    db.refresh(plan)
    return {
        "id": plan.id,
        "chg_number": plan.chg_number,
        "human_locked": plan.human_locked,
        "plan_status": plan.plan_status,
        "warnings": plan.warnings,
    }


@router.delete("/api/plans/{plan_id}")
def cancel_plan(
    plan_id: int,
    db: Session = Depends(get_db),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    plan = db.get(PlannedChange, plan_id)
    if not plan:
        raise HTTPException(status_code=404, detail="PlannedChange not found")
    plan.plan_status = "cancelled"
    plan.snow_status = "cancelled"
    db.commit()
    return {"id": plan.id, "status": "cancelled"}


def _try_postpone_plan(
    p: PlannedChange,
    cluster: Cluster,
    req: ChangeRequest,
    candidate_days: list[date],
    all_plans: list[PlannedChange],
    clusters_by_name: dict[str, Cluster],
    reqs_by_id: dict[int, ChangeRequest],
    freezes: list[FreezeWindow],
    migrations: list[MigrationWindow],
    roster: list[EngineerRoster],
    shift_mode: str,
    load_counter: dict[tuple[str, str], int],
) -> dict[str, Any] | None:
    """Move a PlannedChange to the first conflict-free, deadline-valid, engineer-covered date."""
    for cand_day in candidate_days:
        s_utc, e_utc = compute_regional_window_utc(cluster.region, cand_day)
        mig_w = check_migration_conflicts(cluster, s_utc, e_utc, migrations)
        freeze_w = check_freeze_conflicts(cluster, s_utc, e_utc, freezes, req.exceptional_approval)
        vm_w = check_vm_pair_conflict(
            cluster, s_utc, e_utc, all_plans, clusters_by_name, change_request_id=req.id
        )
        mix_w = check_mixing_conflicts(
            cluster.name,
            s_utc,
            e_utc,
            req.component,
            req.change_type,
            req.incompatible_with,
            all_plans,
            reqs_by_id,
            exclude_plan_id=p.id,
        )
        deadline_w: list[dict[str, Any]] = []
        if req.deadline_utc and ensure_utc(e_utc) > ensure_utc(req.deadline_utc):
            deadline_w.append(
                {
                    "code": "deadline_missed",
                    "severity": "blocking",
                    "message": f"Exceeds deadline {ensure_utc(req.deadline_utc).isoformat()}.",
                }
            )
        blocking = [w for w in (mig_w + freeze_w + vm_w + mix_w + deadline_w) if w["severity"] == "blocking"]
        if blocking:
            continue

        eng, slot, eng_w = assign_engineer_for_window(s_utc, roster, shift_mode, load_counter)
        if not eng:
            continue

        p.scheduled_start_utc = s_utc
        p.scheduled_end_utc = e_utc
        p.assigned_engineer = eng
        p.shift_slot = slot
        p.warnings = mig_w + freeze_w + vm_w + mix_w + deadline_w + eng_w
        p.plan_status = "warning" if any(w["severity"] == "warning" for w in p.warnings) else "planned"
        return {
            "id": p.id,
            "chg_number": p.chg_number,
            "cluster_name": p.cluster_name,
            "new_date_ist": cand_day.isoformat(),
            "assigned_engineer": eng,
        }
    return None


@router.post("/api/plans/{plan_id}/postpone")
def postpone_single_plan(
    plan_id: int,
    payload: PostponePlanRequest,
    db: Session = Depends(get_db),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    """Postpone a single PlannedChange to target_date_ist or the next valid conflict-free day."""
    plan = db.get(PlannedChange, plan_id)
    if not plan:
        raise HTTPException(status_code=404, detail="PlannedChange not found")
    if plan.plan_status == "cancelled":
        raise HTTPException(status_code=400, detail="Cannot postpone a cancelled plan")

    cluster = db.get(Cluster, plan.cluster_id)
    req = db.get(ChangeRequest, plan.change_request_id)
    if not cluster or not req:
        raise HTTPException(status_code=404, detail="Cluster or ChangeRequest not found")

    all_plans = list(db.scalars(select(PlannedChange)).all())
    clusters_by_name = {c.name: c for c in db.scalars(select(Cluster)).all()}
    reqs_by_id = {r.id: r for r in db.scalars(select(ChangeRequest)).all()}
    freezes = list(db.scalars(select(FreezeWindow)).all())
    migrations = list(db.scalars(select(MigrationWindow)).all())
    roster = list(db.scalars(select(EngineerRoster).order_by(EngineerRoster.id)).all())
    shift_mode = roster[0].shift_mode if roster else "general"

    load_counter: dict[tuple[str, str], int] = {}
    for other in all_plans:
        if other.plan_status != "cancelled" and other.assigned_engineer and other.id != plan.id:
            d_key = ensure_utc(other.scheduled_start_utc).astimezone(IST_TZ).date().isoformat()
            load_counter[(d_key, other.assigned_engineer)] = load_counter.get((d_key, other.assigned_engineer), 0) + 1

    if payload.target_date_ist:
        candidate_days = [date.fromisoformat(payload.target_date_ist)]
    else:
        current_day = ensure_utc(plan.scheduled_start_utc).astimezone(IST_TZ).date()
        candidate_days = [
            current_day + timedelta(days=step)
            for step in range(payload.min_days_forward, payload.min_days_forward + payload.max_days_search)
        ]

    moved = _try_postpone_plan(
        plan,
        cluster,
        req,
        candidate_days,
        all_plans,
        clusters_by_name,
        reqs_by_id,
        freezes,
        migrations,
        roster,
        shift_mode,
        load_counter,
    )
    if not moved:
        raise HTTPException(
            status_code=409,
            detail="No conflict-free, engineer-covered window found for postponement.",
        )

    db.commit()
    db.refresh(plan)
    return moved


@router.post("/api/plans/postpone-day")
def postpone_day_plans(
    payload: PostponeDayRequest,
    db: Session = Depends(get_db),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    """Postpone all eligible plans on an IST date to the next valid conflict-free, engineer-covered day."""
    target_day = date.fromisoformat(payload.date_ist)
    all_plans = list(db.scalars(select(PlannedChange).order_by(PlannedChange.scheduled_start_utc)).all())
    clusters_by_id = {c.id: c for c in db.scalars(select(Cluster)).all()}
    clusters_by_name = {c.name: c for c in clusters_by_id.values()}
    reqs_by_id = {r.id: r for r in db.scalars(select(ChangeRequest)).all()}
    freezes = list(db.scalars(select(FreezeWindow)).all())
    migrations = list(db.scalars(select(MigrationWindow)).all())
    roster = list(db.scalars(select(EngineerRoster).order_by(EngineerRoster.id)).all())
    shift_mode = roster[0].shift_mode if roster else "general"

    load_counter: dict[tuple[str, str], int] = {}
    for p in all_plans:
        if p.plan_status != "cancelled" and p.assigned_engineer:
            d_key = ensure_utc(p.scheduled_start_utc).astimezone(IST_TZ).date().isoformat()
            load_counter[(d_key, p.assigned_engineer)] = load_counter.get((d_key, p.assigned_engineer), 0) + 1

    to_move: list[PlannedChange] = []
    for p in all_plans:
        if p.plan_status == "cancelled":
            continue
        if p.human_locked and not payload.include_human_locked:
            continue
        if payload.region and p.region != payload.region:
            continue
        if payload.change_request_id and p.change_request_id != payload.change_request_id:
            continue
        if ensure_utc(p.scheduled_start_utc).astimezone(IST_TZ).date() == target_day:
            to_move.append(p)

    candidate_days = [
        target_day + timedelta(days=step)
        for step in range(payload.min_days_forward, payload.min_days_forward + payload.max_days_search)
    ]

    postponed: list[dict[str, Any]] = []
    unmovable: list[dict[str, Any]] = []

    for p in to_move:
        cluster = clusters_by_id.get(p.cluster_id)
        req = reqs_by_id.get(p.change_request_id)
        if not cluster or not req:
            continue

        moved = _try_postpone_plan(
            p,
            cluster,
            req,
            candidate_days,
            all_plans,
            clusters_by_name,
            reqs_by_id,
            freezes,
            migrations,
            roster,
            shift_mode,
            load_counter,
        )
        if moved:
            postponed.append(moved)
        else:
            unmovable.append({"id": p.id, "chg_number": p.chg_number, "cluster_name": p.cluster_name})

    db.commit()
    return {
        "source_date_ist": payload.date_ist,
        "postponed_count": len(postponed),
        "unmovable_count": len(unmovable),
        "postponed": postponed,
        "unmovable": unmovable,
    }


@router.post("/api/snowbridge/webhook")
def snowbridge_webhook(
    payload: SnowbridgeWebhookRequest,
    db: Session = Depends(get_db),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    plan = db.scalar(select(PlannedChange).where(PlannedChange.chg_number == payload.chg_number))
    if not plan:
        raise HTTPException(status_code=404, detail=f"CHG {payload.chg_number} not found")

    old_status = plan.snow_status
    plan.snow_status = payload.new_status
    if payload.new_status == "exception":
        plan.plan_status = "needs_exception"
        warnings = list(plan.warnings or [])
        warnings.append(
            {
                "code": "snowbridge_exception",
                "severity": "blocking",
                "message": f"Snowbridge reported CHG exception: {payload.notes or 'Manual review needed.'}",
            }
        )
        plan.warnings = warnings
    elif payload.new_status == "cancelled":
        plan.plan_status = "cancelled"

    db.add(
        SnowbridgeEvent(
            chg_number=payload.chg_number,
            old_status=old_status,
            new_status=payload.new_status,
            payload_json={"notes": payload.notes},
        )
    )
    db.commit()
    return {
        "chg_number": plan.chg_number,
        "old_status": old_status,
        "new_status": plan.snow_status,
        "plan_status": plan.plan_status,
    }

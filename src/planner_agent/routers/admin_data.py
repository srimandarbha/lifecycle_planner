"""Clusters, freezes, migrations, roster/shifts, fixtures, and memory endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from planner_agent.db import get_db
from planner_agent.deps import require_admin
from planner_agent.fixtures import parse_freeze_excel, parse_migration_excel, seed_database
from planner_agent.models import (
    Cluster,
    EngineerRoster,
    FreezeWindow,
    MigrationWindow,
    PlannerMemory,
)
from planner_agent.rules import ensure_utc, evaluate_shift_coverage
from planner_agent.schemas import (
    EngineerRosterPatchRequest,
    EngineerRosterUpsertRequest,
    ShiftModeRequest,
)

router = APIRouter(tags=["admin_data"])


@router.post("/api/fixtures/seed")
def seed_fixtures(
    shift_mode: str = Query("3_shifts", pattern="^(general|3_shifts)$"),
    db: Session = Depends(get_db),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    counts = seed_database(db, shift_mode=shift_mode)
    return {"status": "seeded", **counts}


@router.get("/api/clusters")
def list_clusters(
    region: str | None = None,
    limit: int = Query(200, le=500),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(Cluster).order_by(Cluster.id)
    if region:
        stmt = stmt.where(Cluster.region == region)
    rows = list(db.scalars(stmt.limit(limit)).all())
    return {
        "total": len(rows),
        "clusters": [
            {
                "id": c.id,
                "name": c.name,
                "region": c.region,
                "country": c.country,
                "timezone": c.timezone,
                "k8s_version": c.k8s_version,
                "vm_role": c.vm_role,
                "vm_pair_cluster": c.vm_pair_cluster,
                "gitops_managed": c.gitops_managed,
                "vm_gitops_managed": c.vm_gitops_managed,
            }
            for c in rows
        ],
    }


@router.get("/api/freezes")
def list_freezes(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = list(db.scalars(select(FreezeWindow).order_by(FreezeWindow.start_utc)).all())
    return [
        {
            "id": f.id,
            "freeze_type": f.freeze_type,
            "scope": f.scope,
            "region": f.region,
            "cluster_name": f.cluster_name,
            "start_utc": ensure_utc(f.start_utc).isoformat(),
            "end_utc": ensure_utc(f.end_utc).isoformat(),
            "reason": f.reason,
            "requires_exceptional_approval": f.requires_exceptional_approval,
            "source": f.source,
        }
        for f in rows
    ]


@router.post("/api/freezes/upload-excel")
async def upload_freeze_excel(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    content = await file.read()
    parsed = parse_freeze_excel(content)
    for item in parsed:
        db.add(FreezeWindow(**item))
    db.commit()
    return {"imported": len(parsed)}


@router.get("/api/migrations")
def list_migrations(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = list(db.scalars(select(MigrationWindow).order_by(MigrationWindow.start_utc)).all())
    return [
        {
            "id": m.id,
            "cluster_name": m.cluster_name,
            "region": m.region,
            "source_platform": m.source_platform,
            "target_platform": m.target_platform,
            "workload_name": m.workload_name,
            "start_utc": ensure_utc(m.start_utc).isoformat(),
            "end_utc": ensure_utc(m.end_utc).isoformat(),
            "status": m.status,
            "notes": m.notes,
            "source": m.source,
        }
        for m in rows
    ]


@router.post("/api/migrations/upload-excel")
async def upload_migration_excel(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    content = await file.read()
    parsed = parse_migration_excel(content)
    for item in parsed:
        db.add(MigrationWindow(**item))
    db.commit()
    return {"imported": len(parsed)}


@router.get("/api/shifts/coverage")
def get_shift_coverage(db: Session = Depends(get_db)) -> dict[str, Any]:
    roster = list(db.scalars(select(EngineerRoster).order_by(EngineerRoster.id)).all())
    mode = roster[0].shift_mode if roster else "general"
    return evaluate_shift_coverage(roster, mode)


@router.post("/api/shifts/mode")
def set_shift_mode(
    payload: ShiftModeRequest,
    db: Session = Depends(get_db),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    roster = list(db.scalars(select(EngineerRoster).order_by(EngineerRoster.id)).all())
    slots = (
        ["general"] * len(roster)
        if payload.shift_mode == "general"
        else [["shift_1", "shift_2", "shift_3"][i % 3] for i in range(len(roster))]
    )
    for eng, slot in zip(roster, slots):
        eng.shift_mode = payload.shift_mode
        eng.assigned_shift = slot
    db.commit()
    return evaluate_shift_coverage(roster, payload.shift_mode)


@router.get("/api/shifts/roster")
def list_roster(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    roster = list(db.scalars(select(EngineerRoster).order_by(EngineerRoster.id)).all())
    return [
        {
            "id": e.id,
            "name": e.name,
            "email": e.email,
            "category": e.category,
            "shift_mode": e.shift_mode,
            "assigned_shift": e.assigned_shift,
            "timezone": e.timezone,
            "max_concurrent_clusters": e.max_concurrent_clusters,
            "unavailable_dates": e.unavailable_dates or [],
        }
        for e in roster
    ]


@router.post("/api/shifts/roster")
def add_or_update_engineer(
    payload: EngineerRosterUpsertRequest,
    db: Session = Depends(get_db),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    existing = db.scalar(select(EngineerRoster).where(EngineerRoster.name == payload.name))
    if existing:
        existing.email = payload.email
        existing.category = payload.category
        existing.shift_mode = payload.shift_mode
        existing.assigned_shift = payload.assigned_shift
        existing.timezone = payload.timezone
        existing.max_concurrent_clusters = payload.max_concurrent_clusters
        existing.unavailable_dates = payload.unavailable_dates
        eng = existing
    else:
        eng = EngineerRoster(
            name=payload.name,
            email=payload.email,
            category=payload.category,
            shift_mode=payload.shift_mode,
            assigned_shift=payload.assigned_shift,
            timezone=payload.timezone,
            max_concurrent_clusters=payload.max_concurrent_clusters,
            unavailable_dates=payload.unavailable_dates,
        )
        db.add(eng)
    db.commit()
    db.refresh(eng)
    return {
        "id": eng.id,
        "name": eng.name,
        "email": eng.email,
        "category": eng.category,
        "shift_mode": eng.shift_mode,
        "assigned_shift": eng.assigned_shift,
        "max_concurrent_clusters": eng.max_concurrent_clusters,
        "unavailable_dates": eng.unavailable_dates or [],
    }


@router.patch("/api/shifts/roster/{engineer_id}")
def patch_engineer(
    engineer_id: int,
    payload: EngineerRosterPatchRequest,
    db: Session = Depends(get_db),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    eng = db.get(EngineerRoster, engineer_id)
    if not eng:
        raise HTTPException(status_code=404, detail="Engineer not found")
    if payload.category is not None:
        eng.category = payload.category
    if payload.shift_mode is not None:
        eng.shift_mode = payload.shift_mode
    if payload.assigned_shift is not None:
        eng.assigned_shift = payload.assigned_shift
    if payload.max_concurrent_clusters is not None:
        eng.max_concurrent_clusters = payload.max_concurrent_clusters
    if payload.unavailable_dates is not None:
        eng.unavailable_dates = payload.unavailable_dates
    db.commit()
    db.refresh(eng)
    return {
        "id": eng.id,
        "name": eng.name,
        "category": eng.category,
        "shift_mode": eng.shift_mode,
        "assigned_shift": eng.assigned_shift,
        "max_concurrent_clusters": eng.max_concurrent_clusters,
        "unavailable_dates": eng.unavailable_dates or [],
    }


@router.delete("/api/shifts/roster/{engineer_id}")
def delete_engineer(
    engineer_id: int,
    db: Session = Depends(get_db),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    eng = db.get(EngineerRoster, engineer_id)
    if not eng:
        raise HTTPException(status_code=404, detail="Engineer not found")
    db.delete(eng)
    db.commit()
    return {"deleted": engineer_id}


@router.get("/api/memory")
def list_memory(limit: int = Query(20, le=100), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = list(db.scalars(select(PlannerMemory).order_by(PlannerMemory.id.desc()).limit(limit)).all())
    return [
        {
            "id": m.id,
            "memory_type": m.memory_type,
            "scope": m.scope,
            "summary": m.summary,
            "payload": m.payload_json,
            "created_at": ensure_utc(m.created_at).isoformat(),
        }
        for m in rows
    ]

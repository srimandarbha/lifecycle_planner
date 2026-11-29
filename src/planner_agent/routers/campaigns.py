"""Campaign, planner run, GitOps tag inspection, MCP analysis, and Excel export endpoints."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from fnmatch import fnmatch
from io import BytesIO
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from planner_agent.agent import _classify_mcp_rollout, build_planner_graph
from planner_agent.config import IST_TZ
from planner_agent.db import get_db
from planner_agent.deps import require_admin
from planner_agent.gitops import inspect_release_tag
from planner_agent.models import ChangeRequest, PlannedChange
from planner_agent.rules import ensure_utc
from planner_agent.schemas import CampaignPatchRequest, PlannerRunRequest

router = APIRouter(tags=["campaigns"])


@router.get("/api/gitops/inspect")
def gitops_inspect_endpoint(
    release_tag: str,
    repo_path: str | None = None,
    base_tag: str | None = None,
) -> dict[str, Any]:
    """Inspect a GitOps release tag diff to identify changed components, clusters, and MCP rollouts."""
    return inspect_release_tag(release_tag=release_tag, repo_path=repo_path, base_tag=base_tag)


@router.get("/api/planner/mcp-analysis")
def get_mcp_analysis(db: Session = Depends(get_db)) -> dict[str, Any]:
    reqs = list(db.scalars(select(ChangeRequest).order_by(ChangeRequest.id.desc())).all())
    expected: list[dict[str, Any]] = []
    not_expected: list[dict[str, Any]] = []
    for r in reqs:
        is_mcp = r.mcp_rollout_expected
        reason = r.mcp_rollout_reason
        if is_mcp is None:
            is_mcp, reason = _classify_mcp_rollout(r)
        entry = {
            "id": r.id,
            "title": r.title,
            "change_type": r.change_type,
            "component": r.component,
            "release_tag": r.release_tag,
            "mcp_rollout_expected": is_mcp,
            "mcp_rollout_reason": reason,
        }
        (expected if is_mcp else not_expected).append(entry)
    return {
        "mcp_rollout_expected": expected,
        "mcp_rollout_not_expected": not_expected,
    }


@router.post("/api/planner/run")
def run_planner(
    payload: PlannerRunRequest,
    db: Session = Depends(get_db),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    """Create or deduplicate/re-plan a campaign via the LangGraph planner agent."""
    candidates = list(
        db.scalars(
            select(ChangeRequest)
            .where(
                ChangeRequest.title == payload.title,
                ChangeRequest.component == payload.component,
                ChangeRequest.release_tag == payload.release_tag,
            )
            .order_by(ChangeRequest.id.desc())
        ).all()
    )
    existing_req: ChangeRequest | None = None
    for cand in candidates:
        has_active = db.scalar(
            select(PlannedChange.id).where(
                PlannedChange.change_request_id == cand.id,
                PlannedChange.plan_status != "cancelled",
                PlannedChange.snow_status != "completed",
            )
        )
        if has_active is not None:
            existing_req = cand
            break

    mcp_reason = (
        "Manual human override: Node reboot / MCP rollout expected."
        if payload.mcp_rollout_expected is True
        else (
            "Manual human override: Workload/GitOps-only change (no MCP rollout)."
            if payload.mcp_rollout_expected is False
            else None
        )
    )
    req_vm_coord = payload.requires_vm_coordination or (payload.mcp_rollout_expected is True)
    dl_utc = ensure_utc(payload.deadline_utc) if payload.deadline_utc else None

    if existing_req is not None:
        req = existing_req
        req.change_type = payload.change_type
        req.target_regions = payload.target_regions
        req.target_clusters = payload.target_clusters
        req.excluded_clusters = payload.excluded_clusters
        req.deadline_utc = dl_utc
        req.priority = payload.priority
        req.exceptional_approval = payload.exceptional_approval
        req.requires_vm_coordination = req_vm_coord
        req.mcp_rollout_expected = payload.mcp_rollout_expected
        req.mcp_rollout_reason = mcp_reason
        req.incompatible_with = payload.incompatible_with
        req.source = payload.source
    else:
        req = ChangeRequest(
            title=payload.title,
            change_type=payload.change_type,
            release_tag=payload.release_tag,
            component=payload.component,
            target_regions=payload.target_regions,
            target_clusters=payload.target_clusters,
            excluded_clusters=payload.excluded_clusters,
            deadline_utc=dl_utc,
            priority=payload.priority,
            exceptional_approval=payload.exceptional_approval,
            requires_vm_coordination=req_vm_coord,
            mcp_rollout_expected=payload.mcp_rollout_expected,
            mcp_rollout_reason=mcp_reason,
            incompatible_with=payload.incompatible_with,
            source=payload.source,
        )
        db.add(req)
    db.commit()
    db.refresh(req)

    graph = build_planner_graph(db)
    result = graph.invoke(
        {
            "change_request_id": req.id,
            "start_date_ist": payload.start_date_ist
            or (datetime.now(IST_TZ).date() + timedelta(days=1)).isoformat(),
            "max_days": payload.max_days,
            "gitops_repo_path": payload.gitops_repo_path,
        }
    )
    return {
        "change_request_id": req.id,
        "summary": result["summary"],
        "planned_count": len(result["proposed_plans"]),
        "skipped_count": len(result.get("skipped_clusters", [])),
        "skipped_clusters": result.get("skipped_clusters", []),
        "human_locked_preserved": len(result["locked_updates"]),
        "llm_analysis": result.get("llm_analysis", {}),
    }


@router.get("/api/campaigns")
def list_campaigns(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    reqs = list(db.scalars(select(ChangeRequest).order_by(ChangeRequest.id.desc())).all())
    plans = list(db.scalars(select(PlannedChange)).all())
    plans_by_req: dict[int, list[PlannedChange]] = {}
    for p in plans:
        plans_by_req.setdefault(p.change_request_id, []).append(p)

    now_utc = datetime.now(timezone.utc)
    out: list[dict[str, Any]] = []
    for r in reqs:
        active_plans = [p for p in plans_by_req.get(r.id, []) if p.plan_status != "cancelled"]
        completed_count = sum(1 for p in active_plans if p.snow_status == "completed")
        implementing_count = sum(1 for p in active_plans if p.snow_status == "implement")
        active_count = len(active_plans)
        progress_pct = round((completed_count / active_count) * 100) if active_count else 0

        deadline_utc = ensure_utc(r.deadline_utc) if r.deadline_utc else None
        breach_count = 0
        if deadline_utc:
            for p in active_plans:
                if ensure_utc(p.scheduled_end_utc) > deadline_utc or any(
                    w.get("code") == "deadline_missed" for w in (p.warnings or [])
                ):
                    breach_count += 1
                elif p.snow_status != "completed" and now_utc > deadline_utc:
                    breach_count += 1

        out.append(
            {
                "id": r.id,
                "title": r.title,
                "change_type": r.change_type,
                "component": r.component,
                "release_tag": r.release_tag,
                "target_regions": r.target_regions or [],
                "target_clusters": r.target_clusters or [],
                "excluded_clusters": r.excluded_clusters or [],
                "mcp_rollout_expected": r.mcp_rollout_expected,
                "active_planned_count": active_count,
                "completed_count": completed_count,
                "implementing_count": implementing_count,
                "progress_pct": progress_pct,
                "deadline_utc": deadline_utc.isoformat() if deadline_utc else None,
                "deadline_breach_count": breach_count,
                "deadline_breached": breach_count > 0,
            }
        )
    return out


@router.get("/api/campaigns/export-excel")
def export_active_campaigns_excel(
    campaign_id: int | None = None,
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Export active campaigns (or a specific campaign_id) as an Excel (.xlsx) report."""
    stmt = select(ChangeRequest).order_by(ChangeRequest.id.desc())
    if campaign_id is not None:
        stmt = stmt.where(ChangeRequest.id == campaign_id)
    reqs = list(db.scalars(stmt).all())
    plans = list(db.scalars(select(PlannedChange).order_by(PlannedChange.scheduled_start_utc)).all())
    plans_by_req: dict[int, list[PlannedChange]] = {}
    for p in plans:
        plans_by_req.setdefault(p.change_request_id, []).append(p)

    now_utc = datetime.now(timezone.utc)
    wb = Workbook()
    ws_sum = wb.active
    ws_sum.title = "Active Campaigns"
    ws_sum.append(
        [
            "Campaign ID",
            "Title",
            "Change Type",
            "Component",
            "Release Tag",
            "Target Regions",
            "MCP Rollout Expected",
            "Total Active Plans",
            "Completed",
            "In Progress (Implement)",
            "Review",
            "Not Started (Draft)",
            "Exception",
            "Progress (%)",
            "Deadline (UTC)",
            "Deadline Breached",
            "Breached Plans Count",
            "Excluded Clusters",
        ]
    )

    ws_det = wb.create_sheet(title="Cluster Plan Details")
    ws_det.append(
        [
            "Campaign ID",
            "Campaign Title",
            "CHG Number",
            "Cluster",
            "Region",
            "Snow Status",
            "Plan Status",
            "Scheduled Start (UTC)",
            "Scheduled End (UTC)",
            "Deadline (UTC)",
            "Deadline Breached",
            "Assigned Engineer",
            "Shift Slot",
            "Human Locked",
            "Warnings",
        ]
    )

    for r in reqs:
        active_plans = [p for p in plans_by_req.get(r.id, []) if p.plan_status != "cancelled"]
        if not active_plans:
            continue
        completed_count = sum(1 for p in active_plans if p.snow_status == "completed")
        if completed_count >= len(active_plans):
            continue

        implement_count = sum(1 for p in active_plans if p.snow_status == "implement")
        review_count = sum(1 for p in active_plans if p.snow_status == "review")
        draft_count = sum(1 for p in active_plans if p.snow_status == "draft")
        exception_count = sum(1 for p in active_plans if p.snow_status == "exception")
        progress_pct = round((completed_count / len(active_plans)) * 100)

        deadline_utc = ensure_utc(r.deadline_utc) if r.deadline_utc else None
        breach_count = 0
        for p in active_plans:
            is_breached = False
            if deadline_utc and (
                ensure_utc(p.scheduled_end_utc) > deadline_utc
                or any(w.get("code") == "deadline_missed" for w in (p.warnings or []))
                or (p.snow_status != "completed" and now_utc > deadline_utc)
            ):
                is_breached = True
                breach_count += 1
            ws_det.append(
                [
                    r.id,
                    r.title,
                    p.chg_number,
                    p.cluster_name,
                    p.region,
                    p.snow_status,
                    p.plan_status,
                    ensure_utc(p.scheduled_start_utc).isoformat(),
                    ensure_utc(p.scheduled_end_utc).isoformat(),
                    deadline_utc.isoformat() if deadline_utc else "",
                    "YES" if is_breached else "NO",
                    p.assigned_engineer or "",
                    p.shift_slot,
                    "YES" if p.human_locked else "NO",
                    "; ".join(f"[{w.get('code')}] {w.get('message')}" for w in (p.warnings or [])),
                ]
            )

        ws_sum.append(
            [
                r.id,
                r.title,
                r.change_type,
                r.component,
                r.release_tag or "",
                ", ".join(r.target_regions or []) or "Global",
                "YES" if r.mcp_rollout_expected else ("NO" if r.mcp_rollout_expected is False else "AUTO"),
                len(active_plans),
                completed_count,
                implement_count,
                review_count,
                draft_count,
                exception_count,
                progress_pct,
                deadline_utc.isoformat() if deadline_utc else "",
                "YES" if breach_count > 0 else "NO",
                breach_count,
                ", ".join(r.excluded_clusters or []),
            ]
        )

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"campaign_{campaign_id}_report.xlsx" if campaign_id is not None else "active_campaigns_report.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.patch("/api/campaigns/{campaign_id}")
def patch_campaign(
    campaign_id: int,
    payload: CampaignPatchRequest,
    db: Session = Depends(get_db),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    """Update excluded_clusters on an existing campaign and optionally cancel/replan."""
    req = db.get(ChangeRequest, campaign_id)
    if not req:
        raise HTTPException(status_code=404, detail="Campaign (ChangeRequest) not found")

    if payload.excluded_clusters is not None:
        updated = [c.strip() for c in payload.excluded_clusters if c and c.strip()]
    else:
        updated = list(req.excluded_clusters or [])

    for item in payload.add_excluded_clusters:
        cleaned = item.strip()
        if cleaned and cleaned not in updated:
            updated.append(cleaned)

    if payload.remove_excluded_clusters:
        to_remove = {c.strip() for c in payload.remove_excluded_clusters if c and c.strip()}
        updated = [c for c in updated if c not in to_remove]

    req.excluded_clusters = updated

    cancelled_plans: list[str] = []
    if payload.cancel_existing_plans and updated:
        plans = list(
            db.scalars(
                select(PlannedChange).where(
                    PlannedChange.change_request_id == req.id,
                    PlannedChange.plan_status != "cancelled",
                )
            ).all()
        )
        for p in plans:
            if any(fnmatch(p.cluster_name, pat) for pat in updated):
                p.plan_status = "cancelled"
                p.snow_status = "cancelled"
                cancelled_plans.append(p.cluster_name)

    db.commit()
    db.refresh(req)

    replan_result: dict[str, Any] | None = None
    if payload.replan:
        graph = build_planner_graph(db)
        res = graph.invoke(
            {
                "change_request_id": req.id,
                "start_date_ist": payload.start_date_ist
                or (datetime.now(IST_TZ).date() + timedelta(days=1)).isoformat(),
                "max_days": payload.max_days,
            }
        )
        replan_result = {
            "summary": res["summary"],
            "planned_count": len(res["proposed_plans"]),
            "skipped_count": len(res.get("skipped_clusters", [])),
        }

    return {
        "id": req.id,
        "title": req.title,
        "excluded_clusters": req.excluded_clusters,
        "cancelled_count": len(cancelled_plans),
        "cancelled_clusters": cancelled_plans,
        "replan": replan_result,
    }


@router.delete("/api/campaigns/{campaign_id}")
def cancel_campaign(
    campaign_id: int,
    db: Session = Depends(get_db),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    """Cancel an entire campaign and all its active PlannedChange rows (admin-only)."""
    req = db.get(ChangeRequest, campaign_id)
    if not req:
        raise HTTPException(status_code=404, detail="Campaign (ChangeRequest) not found")
    plans = list(
        db.scalars(
            select(PlannedChange).where(
                PlannedChange.change_request_id == req.id,
                PlannedChange.plan_status != "cancelled",
            )
        ).all()
    )
    for p in plans:
        p.plan_status = "cancelled"
        p.snow_status = "cancelled"
    db.commit()
    return {"id": req.id, "title": req.title, "cancelled_plans": len(plans), "status": "cancelled"}

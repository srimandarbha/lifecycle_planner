"""LangGraph-based Cluster Change Planner Agent."""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from typing import Any, TypedDict

import httpx
from langgraph.graph import END, START, StateGraph
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from planner_agent.config import IST_TZ
from planner_agent.gitops import inspect_release_tag
from planner_agent.models import (
    ChangeRequest,
    Cluster,
    EngineerRoster,
    FreezeWindow,
    MigrationWindow,
    PlannedChange,
    PlannerMemory,
)
from planner_agent.rules import (
    assign_engineer_for_window,
    check_freeze_conflicts,
    check_migration_conflicts,
    check_mixing_conflicts,
    check_regional_off_time,
    check_vm_pair_conflict,
    compute_regional_window_utc,
    ensure_utc,
    evaluate_plan_warnings,
)


class PlannerState(TypedDict, total=False):
    """State passed across LangGraph nodes."""

    change_request_id: int
    start_date_ist: str  # YYYY-MM-DD
    max_days: int
    shift_mode: str
    gitops_repo_path: str | None
    gitops_inspection: dict[str, Any]
    clusters: list[Cluster]
    freezes: list[FreezeWindow]
    migrations: list[MigrationWindow]
    existing_plans: list[PlannedChange]
    roster: list[EngineerRoster]
    requests_by_id: dict[int, ChangeRequest]
    change_request: ChangeRequest
    ordered_targets: list[Cluster]
    proposed_plans: list[dict[str, Any]]
    locked_updates: list[dict[str, Any]]
    skipped_clusters: list[dict[str, Any]]
    llm_analysis: dict[str, Any]
    summary: str
    memory_note: str


def _next_chg_number(existing_plans: list[PlannedChange], offset: int) -> str:
    max_num = 10000
    for p in existing_plans:
        if p.chg_number.startswith("CHG"):
            digits = "".join(ch for ch in p.chg_number if ch.isdigit())
            if digits:
                max_num = max(max_num, int(digits))
    return f"CHG{max_num + 1 + offset:07d}"


_MCP_ROLLOUT_COMPONENTS = {
    "k8s-control-plane",
    "machine-config",
    "machineconfig",
    "mcp",
    "kubelet",
    "crio",
    "rhcos",
    "kernel",
    "node-os",
    "openshift-upgrade",
}


def _classify_mcp_rollout(
    req: ChangeRequest,
    gitops_inspection: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Classify whether a change triggers an MCP rollout: manual override > GitOps tag > component heuristic."""
    if req.mcp_rollout_expected is not None:
        return bool(req.mcp_rollout_expected), (
            req.mcp_rollout_reason
            or (
                "Manual human override: Node reboot / MCP rollout expected."
                if req.mcp_rollout_expected
                else "Manual human override: Workload/GitOps-only change (no MCP rollout)."
            )
        )
    if gitops_inspection and gitops_inspection.get("available"):
        is_mcp = bool(gitops_inspection.get("mcp_rollout_expected"))
        return is_mcp, str(gitops_inspection.get("summary") or "")

    comp = (req.component or "").lower()
    title = (req.title or "").lower()
    ctype = (req.change_type or "").lower()
    if any(tok in comp for tok in _MCP_ROLLOUT_COMPONENTS) or any(
        kw in title for kw in ("machineconfig", "mcp", "kernel", "kubelet", "rhcos", "os patch", "node reboot")
    ):
        return True, f"{req.component} ({req.change_type}) modifies node/control-plane configuration and triggers MCP rollout."
    if ctype == "upgrade":
        return True, f"Cluster upgrade ({req.component}) triggers MachineConfigPool (MCP) node rollouts."
    return False, f"{req.component} ({req.change_type}) is a workload/GitOps/operator change; no MCP rollout expected."


def _analyze_with_llm(
    req: ChangeRequest,
    all_reqs: list[ChangeRequest],
    migrations: list[MigrationWindow],
    freezes: list[FreezeWindow],
    proposed: list[dict[str, Any]],
    skipped: list[dict[str, Any]],
    shift_mode: str,
    gitops_inspection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Analyze MCP rollout expectations, GitOps tag diff, VM migrations, freezes, and off-time via LLM."""
    expected_mcp: list[dict[str, Any]] = []
    not_expected_mcp: list[dict[str, Any]] = []
    for r in all_reqs:
        is_mcp, reason = _classify_mcp_rollout(r, gitops_inspection if r.id == req.id else None)
        entry = {
            "change_request_id": r.id,
            "title": r.title,
            "component": r.component,
            "change_type": r.change_type,
            "mcp_rollout_expected": is_mcp,
            "reason": reason,
        }
        (expected_mcp if is_mcp else not_expected_mcp).append(entry)

    cur_mcp, cur_mcp_reason = _classify_mcp_rollout(req, gitops_inspection)
    active_migrations = [m for m in migrations if m.status not in ("completed", "cancelled")]

    fallback_summary = (
        f"Planned {len(proposed)} clusters for '{req.title}' ({req.change_type}, tag={req.release_tag}). "
        f"Skipped {len(skipped)} clusters due to migration/freeze/off-time constraints. "
        f"MCP rollout expected: {'YES' if cur_mcp else 'NO'} ({cur_mcp_reason}) "
        f"Active VM migrations tracked: {len(active_migrations)}. Shift mode: {shift_mode}."
    )

    result: dict[str, Any] = {
        "analysis_source": "deterministic_fallback",
        "current_change_mcp_rollout_expected": cur_mcp,
        "current_change_mcp_reason": cur_mcp_reason,
        "gitops_inspection": gitops_inspection or {"available": False},
        "changes_expecting_mcp_rollout": expected_mcp,
        "changes_not_expecting_mcp_rollout": not_expected_mcp,
        "active_migration_count": len(active_migrations),
        "active_freeze_count": len(freezes),
        "planned_count": len(proposed),
        "skipped_count": len(skipped),
        "skipped_clusters": skipped,
        "risk_summary": fallback_summary,
    }

    api_key = os.getenv("VELONA_API_KEY") or os.getenv("OPENAI_API_KEY")
    if not api_key:
        return result

    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    prompt_payload = {
        "current_change": {
            "id": req.id,
            "title": req.title,
            "change_type": req.change_type,
            "component": req.component,
            "release_tag": req.release_tag,
        },
        "gitops_inspection": gitops_inspection or {"available": False},
        "all_changes": [
            {"id": r.id, "title": r.title, "component": r.component, "change_type": r.change_type}
            for r in all_reqs
        ],
        "active_migrations": [
            {
                "cluster_name": m.cluster_name,
                "workload_name": m.workload_name,
                "start_utc": ensure_utc(m.start_utc).isoformat(),
                "end_utc": ensure_utc(m.end_utc).isoformat(),
            }
            for m in active_migrations[:30]
        ],
        "freezes": [
            {
                "freeze_type": f.freeze_type,
                "scope": f.scope,
                "region": f.region,
                "cluster_name": f.cluster_name,
                "reason": f.reason,
            }
            for f in freezes[:20]
        ],
        "planned_count": len(proposed),
        "skipped_clusters": skipped[:20],
    }

    try:
        resp = httpx.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "response_format": {"type": "json_object"},
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You are an OpenShift/Kubernetes SRE Change Planner analyst. "
                            "Analyze the changes, VMware-to-OpenShift Virtualization migrations, "
                            "freeze windows (embargo/service_protection/heightened_awareness), and regional off-time. "
                            "Return strict JSON with keys: current_change_mcp_rollout_expected (boolean), "
                            "current_change_mcp_reason (string), mcp_rollout_expected_titles (list of strings), "
                            "mcp_rollout_not_expected_titles (list of strings), risk_summary (string)."
                        ),
                    },
                    {"role": "user", "content": json.dumps(prompt_payload)},
                ],
                "temperature": 0.1,
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        if isinstance(parsed.get("current_change_mcp_rollout_expected"), bool):
            result["current_change_mcp_rollout_expected"] = parsed["current_change_mcp_rollout_expected"]
        if isinstance(parsed.get("current_change_mcp_reason"), str):
            result["current_change_mcp_reason"] = parsed["current_change_mcp_reason"]
        if isinstance(parsed.get("risk_summary"), str) and parsed["risk_summary"].strip():
            result["risk_summary"] = parsed["risk_summary"].strip()
        if isinstance(parsed.get("mcp_rollout_expected_titles"), list):
            result["llm_mcp_rollout_expected_titles"] = parsed["mcp_rollout_expected_titles"]
        if isinstance(parsed.get("mcp_rollout_not_expected_titles"), list):
            result["llm_mcp_rollout_not_expected_titles"] = parsed["mcp_rollout_not_expected_titles"]
        result["analysis_source"] = f"llm:{model}"
    except Exception:
        pass

    return result


def build_planner_graph(db: Session):
    """Compile the LangGraph StateGraph bound to a SQLAlchemy session."""

    def ingest_context(state: PlannerState) -> PlannerState:
        """[Deterministic] Pull latest cluster inventory, freezes, plans, roster, and memory."""
        req = db.get(ChangeRequest, state["change_request_id"])
        if not req:
            raise ValueError(f"ChangeRequest {state['change_request_id']} not found")

        clusters = list(db.scalars(select(Cluster).order_by(Cluster.id)).all())
        freezes = list(db.scalars(select(FreezeWindow)).all())
        migrations = list(db.scalars(select(MigrationWindow)).all())
        existing_plans = list(db.scalars(select(PlannedChange)).all())
        roster = list(db.scalars(select(EngineerRoster).order_by(EngineerRoster.id)).all())
        all_reqs = list(db.scalars(select(ChangeRequest)).all())
        requests_by_id = {r.id: r for r in all_reqs}
        shift_mode = state.get("shift_mode") or (roster[0].shift_mode if roster else "general")
        gitops_inspection = (
            inspect_release_tag(req.release_tag, repo_path=state.get("gitops_repo_path"))
            if (req.release_tag and req.release_tag.strip())
            else {"available": False, "reason": "No release_tag provided."}
        )

        return {
            "change_request": req,
            "clusters": clusters,
            "freezes": freezes,
            "migrations": migrations,
            "existing_plans": existing_plans,
            "roster": roster,
            "requests_by_id": requests_by_id,
            "shift_mode": shift_mode,
            "gitops_inspection": gitops_inspection,
        }

    def evaluate_targets(state: PlannerState) -> PlannerState:
        """[Deterministic] Filter target clusters (honoring exclusions) and order passive VM clusters before active."""
        from fnmatch import fnmatch

        req = state["change_request"]
        clusters = state["clusters"]
        excluded = [p.strip() for p in (req.excluded_clusters or []) if p and p.strip()]

        filtered: list[Cluster] = []
        for c in clusters:
            if req.target_regions and c.region not in req.target_regions:
                continue
            if req.target_clusters and c.name not in req.target_clusters:
                continue
            if excluded and any(fnmatch(c.name, pat) for pat in excluded):
                continue
            filtered.append(c)

        # Passive VM clusters first, then non-VM, then active VM clusters
        role_rank = {"passive": 0, "none": 1, "active": 2}
        filtered.sort(key=lambda c: (role_rank.get(c.vm_role, 1), c.region, c.name))
        return {"ordered_targets": filtered}

    def schedule_and_check_conflicts(state: PlannerState) -> PlannerState:
        """[Deterministic] Assign IST-aware regional windows, respect human locks, and flag conflicts."""
        req = state["change_request"]
        freezes = state["freezes"]
        migrations = state.get("migrations", [])
        existing_plans = list(state["existing_plans"])
        roster = state["roster"]
        shift_mode = state["shift_mode"]
        requests_by_id = state["requests_by_id"]
        clusters_by_name = {c.name: c for c in state["clusters"]}

        base_day_ist = (
            date.fromisoformat(state["start_date_ist"])
            if state.get("start_date_ist")
            else datetime.now(IST_TZ).date() + timedelta(days=1)
        )
        max_days = state.get("max_days", 14)

        existing_for_req = {
            p.cluster_id: p
            for p in existing_plans
            if p.change_request_id == req.id and p.plan_status != "cancelled"
        }

        load_counter: dict[tuple[str, str], int] = {}
        for p in existing_plans:
            if p.plan_status != "cancelled" and p.assigned_engineer:
                d_key = ensure_utc(p.scheduled_start_utc).astimezone(IST_TZ).date().isoformat()
                load_counter[(d_key, p.assigned_engineer)] = (
                    load_counter.get((d_key, p.assigned_engineer), 0) + 1
                )

        proposed_plans: list[dict[str, Any]] = []
        locked_updates: list[dict[str, Any]] = []
        skipped_clusters: list[dict[str, Any]] = []
        virtual_plans: list[PlannedChange] = list(existing_plans)
        chg_offset = 0

        for idx, cluster in enumerate(state["ordered_targets"]):
            existing_plan = existing_for_req.get(cluster.id)
            if existing_plan and existing_plan.human_locked:
                # NEVER override a human-locked plan; only compute warnings
                warnings = evaluate_plan_warnings(
                    existing_plan,
                    cluster,
                    req,
                    freezes,
                    virtual_plans,
                    clusters_by_name,
                    requests_by_id,
                    roster,
                    shift_mode,
                    migrations=migrations,
                )
                locked_updates.append(
                    {
                        "plan_id": existing_plan.id,
                        "warnings": warnings,
                        "plan_status": "warning" if warnings else existing_plan.plan_status,
                    }
                )
                continue

            # Batch clusters across days so we don't overload a single day's shift
            batch_day_offset = idx // 12
            chosen_start: datetime | None = None
            chosen_end: datetime | None = None
            chosen_warnings: list[dict[str, Any]] = []
            chosen_status = "planned"
            last_blocking_warnings: list[dict[str, Any]] = []

            for day_step in range(batch_day_offset, batch_day_offset + max_days):
                candidate_day = base_day_ist + timedelta(days=day_step)
                s_utc, e_utc = compute_regional_window_utc(cluster.region, candidate_day)

                off_time_w = check_regional_off_time(cluster, s_utc, e_utc)
                mig_w = check_migration_conflicts(cluster, s_utc, e_utc, migrations)
                freeze_w = check_freeze_conflicts(
                    cluster, s_utc, e_utc, freezes, req.exceptional_approval
                )
                vm_w = check_vm_pair_conflict(
                    cluster,
                    s_utc,
                    e_utc,
                    virtual_plans,
                    clusters_by_name,
                    change_request_id=req.id,
                )
                mix_w = check_mixing_conflicts(
                    cluster.name,
                    s_utc,
                    e_utc,
                    req.component,
                    req.change_type,
                    req.incompatible_with,
                    virtual_plans,
                    requests_by_id,
                    exclude_plan_id=existing_plan.id if existing_plan else None,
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
                all_w = off_time_w + mig_w + freeze_w + vm_w + mix_w + deadline_w
                blocking_w = [w for w in all_w if w["severity"] == "blocking"]
                if not blocking_w:
                    chosen_start, chosen_end, chosen_warnings = s_utc, e_utc, all_w
                    break
                last_blocking_warnings = blocking_w

            if chosen_start is None:
                # Strict gate: do NOT create a plan when migration, freeze, or off-time blocks all candidate windows
                skipped_clusters.append(
                    {
                        "cluster_name": cluster.name,
                        "region": cluster.region,
                        "codes": sorted({w["code"] for w in last_blocking_warnings}),
                        "reasons": [w["message"] for w in last_blocking_warnings],
                    }
                )
                continue

            engineer, shift_slot, eng_w = assign_engineer_for_window(
                chosen_start, roster, shift_mode, load_counter
            )
            chosen_warnings.extend(eng_w)

            if chosen_status == "planned" and any(w["severity"] == "warning" for w in chosen_warnings):
                chosen_status = "warning"

            chg_num = (
                existing_plan.chg_number
                if existing_plan
                else _next_chg_number(existing_plans, chg_offset)
            )
            if not existing_plan:
                chg_offset += 1

            plan_dict = {
                "existing_plan_id": existing_plan.id if existing_plan else None,
                "change_request_id": req.id,
                "cluster_id": cluster.id,
                "cluster_name": cluster.name,
                "region": cluster.region,
                "chg_number": chg_num,
                "scheduled_start_utc": chosen_start,
                "scheduled_end_utc": chosen_end,
                "assigned_engineer": engineer,
                "shift_slot": shift_slot,
                "plan_status": chosen_status,
                "warnings": chosen_warnings,
            }
            proposed_plans.append(plan_dict)

            # Add virtual plan so subsequent clusters (e.g. active VM pair) see it
            virtual_plans.append(
                PlannedChange(
                    id=existing_plan.id if existing_plan else -1 - chg_offset,
                    change_request_id=req.id,
                    cluster_id=cluster.id,
                    cluster_name=cluster.name,
                    region=cluster.region,
                    chg_number=chg_num,
                    scheduled_start_utc=chosen_start,
                    scheduled_end_utc=chosen_end,
                    plan_status=chosen_status,
                )
            )

        return {
            "proposed_plans": proposed_plans,
            "locked_updates": locked_updates,
            "skipped_clusters": skipped_clusters,
        }

    def reason_and_summarize(state: PlannerState) -> PlannerState:
        """[Non-Deterministic LLM Node with offline fallback] Analyze MCP rollouts, migrations, freezes, and risks."""
        req = state["change_request"]
        proposed = state["proposed_plans"]
        locked = state["locked_updates"]
        skipped = state.get("skipped_clusters", [])
        all_reqs = list(state["requests_by_id"].values())
        migrations = state.get("migrations", [])
        freezes = state["freezes"]

        analysis = _analyze_with_llm(
            req=req,
            all_reqs=all_reqs,
            migrations=migrations,
            freezes=freezes,
            proposed=proposed,
            skipped=skipped,
            shift_mode=state["shift_mode"],
            gitops_inspection=state.get("gitops_inspection"),
        )

        return {
            "llm_analysis": analysis,
            "summary": analysis["risk_summary"],
            "memory_note": (
                f"Run for {req.component} ({req.change_type}): {len(proposed)} scheduled, "
                f"{len(skipped)} skipped (migration/freeze/off-time), {len(locked)} human-locked preserved; "
                f"MCP rollout expected={analysis['current_change_mcp_rollout_expected']}."
            ),
        }

    def persist_plan_and_memory(state: PlannerState) -> PlannerState:
        """[Deterministic] Persist PlannedChange rows and periodic PlannerMemory to PostgreSQL."""
        for upd in state["locked_updates"]:
            plan = db.get(PlannedChange, upd["plan_id"])
            if plan:
                plan.warnings = upd["warnings"]
                plan.plan_status = upd["plan_status"]

        for item in state["proposed_plans"]:
            if item["existing_plan_id"]:
                plan = db.get(PlannedChange, item["existing_plan_id"])
                if plan and not plan.human_locked:
                    plan.scheduled_start_utc = item["scheduled_start_utc"]
                    plan.scheduled_end_utc = item["scheduled_end_utc"]
                    plan.assigned_engineer = item["assigned_engineer"]
                    plan.shift_slot = item["shift_slot"]
                    plan.plan_status = item["plan_status"]
                    plan.warnings = item["warnings"]
                    plan.ai_rationale = state["summary"]
            else:
                seq_val = db.execute(text("SELECT nextval('chg_number_seq')")).scalar_one()
                chg_num = f"CHG{int(seq_val):07d}"
                item["chg_number"] = chg_num
                db.add(
                    PlannedChange(
                        change_request_id=item["change_request_id"],
                        cluster_id=item["cluster_id"],
                        cluster_name=item["cluster_name"],
                        region=item["region"],
                        chg_number=chg_num,
                        snow_status="draft",
                        scheduled_start_utc=item["scheduled_start_utc"],
                        scheduled_end_utc=item["scheduled_end_utc"],
                        assigned_engineer=item["assigned_engineer"],
                        shift_slot=item["shift_slot"],
                        human_locked=False,
                        plan_status=item["plan_status"],
                        warnings=item["warnings"],
                        ai_rationale=state["summary"],
                    )
                )

        req = state["change_request"]
        analysis = state.get("llm_analysis", {})
        if analysis:
            req.mcp_rollout_expected = analysis.get("current_change_mcp_rollout_expected")
            req.mcp_rollout_reason = analysis.get("current_change_mcp_reason")

        db.add(
            PlannerMemory(
                memory_type="periodic_snapshot",
                scope=req.component,
                summary=state["memory_note"],
                payload_json={
                    "change_request_id": state["change_request_id"],
                    "scheduled_count": len(state["proposed_plans"]),
                    "skipped_count": len(state.get("skipped_clusters", [])),
                    "human_locked_preserved": len(state["locked_updates"]),
                    "llm_analysis": analysis,
                },
            )
        )
        db.commit()
        return state

    graph = StateGraph(PlannerState)
    graph.add_node("ingest_context", ingest_context)
    graph.add_node("evaluate_targets", evaluate_targets)
    graph.add_node("schedule_and_check_conflicts", schedule_and_check_conflicts)
    graph.add_node("reason_and_summarize", reason_and_summarize)
    graph.add_node("persist_plan_and_memory", persist_plan_and_memory)

    graph.add_edge(START, "ingest_context")
    graph.add_edge("ingest_context", "evaluate_targets")
    graph.add_edge("evaluate_targets", "schedule_and_check_conflicts")
    graph.add_edge("schedule_and_check_conflicts", "reason_and_summarize")
    graph.add_edge("reason_and_summarize", "persist_plan_and_memory")
    graph.add_edge("persist_plan_and_memory", END)

    return graph.compile()

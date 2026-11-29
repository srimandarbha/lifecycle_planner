"""End-to-end tests for LangGraph Planner Agent, PostgreSQL, rules, and Calendar API."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from planner_agent.api import app
from planner_agent.config import IST_TZ
from planner_agent.db import init_db


@pytest.fixture(scope="module")
def client() -> TestClient:
    init_db()
    with TestClient(app) as c:
        login = c.post("/api/auth/login", json={"username": "admin", "password": "admin"})
        assert login.status_code == 200
        c.headers.update({"X-Admin-Token": login.json()["token"]})
        res = c.post("/api/fixtures/seed?shift_mode=3_shifts")
        assert res.status_code == 200
        assert res.json()["clusters"] == 156
        yield c


def test_regional_ist_windows_and_timezone_conversion(client: TestClient) -> None:
    tomorrow_ist = (datetime.now(IST_TZ).date() + timedelta(days=1)).isoformat()
    run_res = client.post(
        "/api/planner/run",
        json={
            "title": "CVE-2026-9910 Zero-Day",
            "change_type": "zero_day",
            "release_tag": "gitops-v2.14.1-cve",
            "component": "k8s-control-plane",
            "target_clusters": ["in-eks-001", "in-eks-002", "us-eks-001", "uk-eks-001"],
            "priority": "critical",
            "requires_vm_coordination": True,
            "start_date_ist": tomorrow_ist,
        },
    )
    assert run_res.status_code == 200
    assert run_res.json()["planned_count"] == 4

    cal_ist = client.get("/api/calendar?timezone=Asia/Kolkata").json()
    cal_ny = client.get("/api/calendar?timezone=America/New_York").json()
    by_cluster_ist = {e["cluster_name"]: e for e in cal_ist["events"]}
    by_cluster_ny = {e["cluster_name"]: e for e in cal_ny["events"]}

    # APAC (India) must be scheduled at 20:00 IST
    assert "T20:00:00+05:30" in by_cluster_ist["in-eks-002"]["start_ist"]
    # AMER/EMEA must be scheduled at 07:00 IST
    assert "T07:00:00+05:30" in by_cluster_ist["us-eks-001"]["start_ist"]
    assert "T07:00:00+05:30" in by_cluster_ist["uk-eks-001"]["start_ist"]
    # Viewer timezone conversion differs from IST for New York
    assert by_cluster_ny["us-eks-001"]["start_local"] != by_cluster_ny["us-eks-001"]["start_ist"]

    # Active/Passive VM pair: passive (in-eks-002) must be scheduled before active (in-eks-001)
    passive_start = datetime.fromisoformat(by_cluster_ist["in-eks-002"]["scheduled_start_utc"])
    active_start = datetime.fromisoformat(by_cluster_ist["in-eks-001"]["scheduled_start_utc"])
    assert passive_start < active_start


def test_human_lock_never_overwritten_and_warns_on_conflict(client: TestClient) -> None:
    cal = client.get("/api/calendar?timezone=Asia/Kolkata").json()
    target = next(e for e in cal["events"] if e["cluster_name"] == "uk-eks-001")

    # Fetch active global embargo window and force human edit into it
    freezes = client.get("/api/freezes").json()
    embargo = next(f for f in freezes if f["freeze_type"] == "embargo")
    forced_start = embargo["start_utc"]
    forced_end = (datetime.fromisoformat(forced_start) + timedelta(hours=2)).isoformat()

    patch_res = client.patch(
        f"/api/plans/{target['id']}",
        json={
            "scheduled_start_utc": forced_start,
            "scheduled_end_utc": forced_end,
            "assigned_engineer": "Priya Nair",
            "human_notes": "Approved by VP for emergency window",
            "human_locked": True,
        },
    )
    assert patch_res.status_code == 200
    body = patch_res.json()
    assert body["human_locked"] is True
    assert any(w["code"] == "freeze_embargo" for w in body["warnings"])

    # Switch to general shift and verify coverage warning
    shift_res = client.post("/api/shifts/mode", json={"shift_mode": "general"})
    assert shift_res.status_code == 200
    assert len(shift_res.json()["coverage_gaps"]) >= 1

    # Snowbridge webhook transition
    snow_res = client.post(
        "/api/snowbridge/webhook",
        json={"chg_number": target["chg_number"], "new_status": "implement"},
    )
    assert snow_res.status_code == 200
    assert snow_res.json()["new_status"] == "implement"


def test_breaking_change_mixing_and_memory(client: TestClient) -> None:
    tomorrow_ist = (datetime.now(IST_TZ).date() + timedelta(days=1)).isoformat()
    res = client.post(
        "/api/planner/run",
        json={
            "title": "MetalLB BGP Config",
            "change_type": "adhoc",
            "release_tag": "metallb-v0.14.8",
            "component": "metallb",
            "target_clusters": ["in-eks-002"],
            "incompatible_with": ["k8s-control-plane"],
            "start_date_ist": tomorrow_ist,
        },
    )
    assert res.status_code == 200
    assert res.json()["planned_count"] == 1

    mem = client.get("/api/memory").json()
    assert len(mem) >= 2


def test_migration_excel_strict_gate_off_time_and_mcp_analysis(client: TestClient) -> None:
    tomorrow_ist = datetime.now(IST_TZ).date() + timedelta(days=1)
    # Cover tomorrow's APAC window (20:00-00:00 IST) with a VMware->OpenShift Virtualization migration on in-eks-003
    mig_start_utc = datetime(
        tomorrow_ist.year, tomorrow_ist.month, tomorrow_ist.day, 14, 0, tzinfo=timezone.utc
    )  # 19:30 IST
    mig_end_utc = mig_start_utc + timedelta(hours=6)

    wb = Workbook()
    ws = wb.active
    ws.append(["cluster_name", "region", "workload_name", "start_utc", "end_utc", "status"])
    ws.append(["in-eks-003", "APAC", "vm-batch-erp", mig_start_utc.isoformat(), mig_end_utc.isoformat(), "scheduled"])
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)

    up_res = client.post(
        "/api/migrations/upload-excel",
        files={"file": ("migrations.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert up_res.status_code == 200
    assert up_res.json()["imported"] == 1
    assert any(m["cluster_name"] == "in-eks-003" for m in client.get("/api/migrations").json())

    # With max_days=1, in-eks-003 has an active migration -> NO plan should be created
    run_res = client.post(
        "/api/planner/run",
        json={
            "title": "RHCOS Kernel MachineConfig Patch",
            "change_type": "upgrade",
            "release_tag": "ocp-4.16.12",
            "component": "k8s-control-plane",
            "target_clusters": ["in-eks-003"],
            "start_date_ist": tomorrow_ist.isoformat(),
            "max_days": 1,
        },
    )
    assert run_res.status_code == 200
    body = run_res.json()
    assert body["planned_count"] == 0
    assert body["skipped_count"] == 1
    assert "vm_migration_active" in body["skipped_clusters"][0]["codes"]
    assert body["llm_analysis"]["current_change_mcp_rollout_expected"] is True

    # Regional off-time check: patching uk-eks-001 (EMEA, allowed 07:00-11:00 IST) into 15:00-17:00 IST
    cal = client.get("/api/calendar?timezone=Asia/Kolkata").json()
    uk_plan = next(e for e in cal["events"] if e["cluster_name"] == "uk-eks-001")
    off_start_ist = datetime(tomorrow_ist.year, tomorrow_ist.month, tomorrow_ist.day, 15, 0, tzinfo=IST_TZ)
    off_end_ist = off_start_ist + timedelta(hours=2)
    patch_res = client.patch(
        f"/api/plans/{uk_plan['id']}",
        json={
            "scheduled_start_utc": off_start_ist.astimezone(timezone.utc).isoformat(),
            "scheduled_end_utc": off_end_ist.astimezone(timezone.utc).isoformat(),
            "human_locked": True,
        },
    )
    assert patch_res.status_code == 200
    assert any(w["code"] == "regional_off_time" for w in patch_res.json()["warnings"])

    # Verify MCP rollout analysis separates expected (k8s-control-plane/upgrade) vs not expected (metallb/adhoc)
    mcp = client.get("/api/planner/mcp-analysis").json()
    assert any(c["component"] == "k8s-control-plane" for c in mcp["mcp_rollout_expected"])
    assert any(c["component"] == "metallb" for c in mcp["mcp_rollout_not_expected"])


def test_campaign_bulk_cluster_exclusions(client: TestClient) -> None:
    tomorrow_ist = (datetime.now(IST_TZ).date() + timedelta(days=1)).isoformat()
    run_res = client.post(
        "/api/planner/run",
        json={
            "title": "Wiz Operator Rollout",
            "change_type": "adhoc",
            "release_tag": "wiz-v1.18.0",
            "component": "wiz-operator",
            "target_clusters": ["in-eks-004", "in-eks-005", "in-eks-006", "uk-eks-004"],
            "excluded_clusters": ["in-eks-006"],
            "start_date_ist": tomorrow_ist,
        },
    )
    assert run_res.status_code == 200
    cid = run_res.json()["change_request_id"]
    assert run_res.json()["planned_count"] == 3

    # Edit existing campaign to exclude in-eks-004 and in-eks-005 in bulk
    patch_res = client.patch(
        f"/api/campaigns/{cid}",
        json={
            "add_excluded_clusters": ["in-eks-004", "in-eks-005"],
            "cancel_existing_plans": True,
        },
    )
    assert patch_res.status_code == 200
    body = patch_res.json()
    assert body["cancelled_count"] == 2
    assert set(body["cancelled_clusters"]) == {"in-eks-004", "in-eks-005"}
    assert set(body["excluded_clusters"]) == {"in-eks-006", "in-eks-004", "in-eks-005"}

    camps = client.get("/api/campaigns").json()
    camp = next(c for c in camps if c["id"] == cid)
    assert camp["active_planned_count"] == 1


def test_roster_categories_availability_and_postpone_day(client: TestClient) -> None:
    # Add an engineer categorized under 'migration'
    add_res = client.post(
        "/api/shifts/roster",
        json={
            "name": "Kiran Rao",
            "email": "kiran@corp.local",
            "category": "migration",
            "shift_mode": "3_shifts",
            "assigned_shift": "shift_2",
            "max_concurrent_clusters": 8,
            "unavailable_dates": [],
        },
    )
    assert add_res.status_code == 200
    eng = add_res.json()
    assert eng["category"] == "migration"

    # Update engineer's off-dates and shift
    tomorrow_ist = (datetime.now(IST_TZ).date() + timedelta(days=1)).isoformat()
    patch_res = client.patch(
        f"/api/shifts/roster/{eng['id']}",
        json={"category": "platform", "unavailable_dates": [tomorrow_ist]},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["category"] == "platform"
    assert tomorrow_ist in patch_res.json()["unavailable_dates"]

    # Postpone tomorrow's APAC plans forward to the next valid conflict-free & engineer-covered day
    postpone_res = client.post(
        "/api/plans/postpone-day",
        json={"date_ist": tomorrow_ist, "region": "APAC", "min_days_forward": 1},
    )
    assert postpone_res.status_code == 200
    body = postpone_res.json()
    assert body["postponed_count"] >= 1
    assert all(p["new_date_ist"] > tomorrow_ist for p in body["postponed"])

    # Postpone a single CHG plan directly to a specific date (or next valid day)
    single_id = body["postponed"][0]["id"]
    single_res = client.post(
        f"/api/plans/{single_id}/postpone",
        json={"min_days_forward": 1},
    )
    assert single_res.status_code == 200
    assert single_res.json()["new_date_ist"] > body["postponed"][0]["new_date_ist"]


def test_gitops_release_tag_inspection(client: TestClient, tmp_path) -> None:
    import subprocess

    repo = tmp_path / "gitops-standards"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)

    # Tag v1.0.0: workload-only Deployment (no MCP rollout)
    comp_a = repo / "components" / "app-demo"
    comp_a.mkdir(parents=True)
    (comp_a / "deployment.yaml").write_text("apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: demo\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "v1.0.0"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "tag", "v1.0.0"], check=True)

    # Tag v1.1.0: adds MachineConfig in components/worker-tuning and cluster overlay
    comp_mc = repo / "components" / "worker-tuning"
    comp_mc.mkdir(parents=True)
    (comp_mc / "mc.yaml").write_text(
        "apiVersion: machineconfiguration.openshift.io/v1\nkind: MachineConfig\nmetadata:\n  name: 99-sysctl\n"
    )
    cl_dir = repo / "clusters" / "in-eks-001"
    cl_dir.mkdir(parents=True)
    (cl_dir / "kustomization.yaml").write_text("resources:\n  - ../../components/worker-tuning\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "v1.1.0"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "tag", "v1.1.0"], check=True)

    # Direct inspect API
    insp_v1 = client.get("/api/gitops/inspect", params={"release_tag": "v1.0.0", "repo_path": str(repo)}).json()
    assert insp_v1["available"] is True
    assert insp_v1["mcp_rollout_expected"] is False

    insp_v11 = client.get("/api/gitops/inspect", params={"release_tag": "v1.1.0", "repo_path": str(repo)}).json()
    assert insp_v11["available"] is True
    assert insp_v11["mcp_rollout_expected"] is True
    assert "MachineConfig" in insp_v11["mcp_trigger_kinds"]
    assert "worker-tuning" in insp_v11["components_changed"]
    assert "in-eks-001" in insp_v11["clusters_changed"]

    # Planner run with generic component name detects MCP rollout from release_tag v1.1.0
    tomorrow_ist = (datetime.now(IST_TZ).date() + timedelta(days=1)).isoformat()
    run_res = client.post(
        "/api/planner/run",
        json={
            "title": "SIT to Main Release Bundle",
            "change_type": "adhoc",
            "release_tag": "v1.1.0",
            "component": "release-bundle",
            "target_clusters": ["in-eks-007"],
            "start_date_ist": tomorrow_ist,
            "gitops_repo_path": str(repo),
        },
    )
    assert run_res.status_code == 200
    llm_info = run_res.json()["llm_analysis"]
    assert llm_info["current_change_mcp_rollout_expected"] is True
    assert llm_info["gitops_inspection"]["base_ref"] == "v1.0.0"


def test_admin_auth_and_default_view(client: TestClient) -> None:
    # Unauthenticated client gets read-only access and 401 on mutations
    with TestClient(app) as anon:
        home = anon.get("/")
        assert home.status_code == 200
        assert "Lifecycle Planner" in home.text
        assert "tabCalendarBtn" in home.text
        assert "tabManagementBtn" in home.text
        assert anon.get("/api/calendar").status_code == 200
        assert anon.get("/api/campaigns").status_code == 200

        assert (
            anon.post(
                "/api/planner/run",
                json={"title": "Unauth", "change_type": "adhoc", "component": "metallb"},
            ).status_code
            == 401
        )
        assert anon.patch("/api/campaigns/1", json={"excluded_clusters": ["in-eks-001"]}).status_code == 401
        assert anon.patch("/api/plans/1", json={"human_locked": True}).status_code == 401
        assert anon.post("/api/plans/1/postpone", json={"min_days_forward": 1}).status_code == 401

        # Invalid credentials rejected
        bad = anon.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
        assert bad.status_code == 401

        # Valid default credentials accepted and token verified
        good = anon.post("/api/auth/login", json={"username": "admin", "password": "admin"})
        assert good.status_code == 200
        token = good.json()["token"]
        assert anon.get("/api/auth/me", headers={"X-Admin-Token": token}).json()["authenticated"] is True

        # Logout invalidates token
        anon.post("/api/auth/logout", headers={"X-Admin-Token": token})
        assert anon.get("/api/auth/me", headers={"X-Admin-Token": token}).json()["authenticated"] is False


def test_manual_mcp_override_without_release_tag(client: TestClient) -> None:
    tomorrow_ist = (datetime.now(IST_TZ).date() + timedelta(days=1)).isoformat()
    res = client.post(
        "/api/planner/run",
        json={
            "title": "Manual Node Sysctl Hotfix",
            "change_type": "adhoc",
            "component": "custom-hotfix",
            "target_clusters": ["in-eks-008"],
            "mcp_rollout_expected": True,
            "start_date_ist": tomorrow_ist,
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["planned_count"] == 1
    assert body["llm_analysis"]["current_change_mcp_rollout_expected"] is True
    assert "Manual human override" in body["llm_analysis"]["current_change_mcp_reason"]

    # Export specific active campaign Excel report
    cid = body["change_request_id"]
    exp_res = client.get(f"/api/campaigns/export-excel?campaign_id={cid}")
    assert exp_res.status_code == 200
    from openpyxl import load_workbook

    wb = load_workbook(BytesIO(exp_res.content), data_only=True)
    assert "Active Campaigns" in wb.sheetnames
    assert "Cluster Plan Details" in wb.sheetnames
    sum_rows = list(wb["Active Campaigns"].iter_rows(values_only=True))
    assert len(sum_rows) == 2
    assert sum_rows[1][0] == cid
    assert "Not Started (Draft)" in sum_rows[0]
    assert "Deadline Breached" in sum_rows[0]


def test_campaign_deduplication_and_cancel_campaign(client: TestClient) -> None:
    tomorrow_ist = (datetime.now(IST_TZ).date() + timedelta(days=1)).isoformat()
    payload = {
        "title": "MetalLB Dedupe Test",
        "change_type": "adhoc",
        "release_tag": "metallb-v0.14.9",
        "component": "metallb",
        "target_clusters": ["in-eks-009"],
        "start_date_ist": tomorrow_ist,
    }
    first = client.post("/api/planner/run", json=payload)
    assert first.status_code == 200
    cid1 = first.json()["change_request_id"]

    # Running again with same (title, component, release_tag) reuses and re-plans the same campaign
    second = client.post("/api/planner/run", json=payload)
    assert second.status_code == 200
    assert second.json()["change_request_id"] == cid1

    # Non-admin cannot cancel campaign
    with TestClient(app) as anon:
        assert anon.delete(f"/api/campaigns/{cid1}").status_code == 401

    # Admin can cancel campaign
    del_res = client.delete(f"/api/campaigns/{cid1}")
    assert del_res.status_code == 200
    assert del_res.json()["cancelled_plans"] == 1
    assert del_res.json()["status"] == "cancelled"

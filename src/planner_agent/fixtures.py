"""Fixture generator and Excel freeze-window loader for local simulation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from sqlalchemy import delete
from sqlalchemy.orm import Session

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

REGION_SPECS = [
    ("APAC", "IN", "Asia/Kolkata", 36),
    ("APAC", "HK", "Asia/Hong_Kong", 24),
    ("APAC", "SG", "Asia/Singapore", 18),
    ("EMEA", "UK", "Europe/London", 28),
    ("AMER", "US", "America/New_York", 32),
    ("AMER", "MX", "America/Mexico_City", 18),
]  # Total = 156 clusters


def generate_sample_freeze_excel(output_path: Path) -> Path:
    """Create a realistic Excel workbook with Embargo, Service Protection, and Heightened Awareness."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "FreezeWindows"
    ws.append(
        [
            "freeze_type",
            "scope",
            "region",
            "cluster_name",
            "start_utc",
            "end_utc",
            "reason",
            "requires_exceptional_approval",
        ]
    )
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    rows = [
        [
            "embargo",
            "global",
            "",
            "",
            (now + timedelta(days=2)).isoformat(),
            (now + timedelta(days=3)).isoformat(),
            "Month-End Financial Settlement Embargo",
            True,
        ],
        [
            "service_protection",
            "region",
            "AMER",
            "",
            (now + timedelta(days=4)).isoformat(),
            (now + timedelta(days=5)).isoformat(),
            "US/MX Peak Retail Traffic Service Protection",
            True,
        ],
        [
            "heightened_awareness",
            "region",
            "APAC",
            "",
            (now + timedelta(days=6)).isoformat(),
            (now + timedelta(days=7)).isoformat(),
            "HK/SG Market Open Heightened Awareness",
            True,
        ],
    ]
    for r in rows:
        ws.append(r)
    wb.save(output_path)
    return output_path


def parse_freeze_excel(source: Path | bytes) -> list[dict[str, Any]]:
    """Parse an Excel (.xlsx) sheet of freeze windows into normalized dicts."""
    wb = load_workbook(BytesIO(source) if isinstance(source, bytes) else source, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []
    headers = [str(h).strip() for h in rows[0]]
    parsed: list[dict[str, Any]] = []
    for raw in rows[1:]:
        if not raw or not raw[0]:
            continue
        item = dict(zip(headers, raw))
        start_val = item["start_utc"]
        end_val = item["end_utc"]
        start_dt = start_val if isinstance(start_val, datetime) else datetime.fromisoformat(str(start_val))
        end_dt = end_val if isinstance(end_val, datetime) else datetime.fromisoformat(str(end_val))
        if start_dt.tzinfo is None:
            start_dt = start_dt.replace(tzinfo=timezone.utc)
        if end_dt.tzinfo is None:
            end_dt = end_dt.replace(tzinfo=timezone.utc)
        parsed.append(
            {
                "freeze_type": str(item["freeze_type"]).strip().lower(),
                "scope": str(item.get("scope") or "global").strip().lower(),
                "region": str(item["region"]).strip() if item.get("region") else None,
                "cluster_name": str(item["cluster_name"]).strip() if item.get("cluster_name") else None,
                "start_utc": start_dt.astimezone(timezone.utc),
                "end_utc": end_dt.astimezone(timezone.utc),
                "reason": str(item.get("reason") or "Portal/Excel Freeze"),
                "requires_exceptional_approval": bool(item.get("requires_exceptional_approval", True)),
                "source": "excel",
            }
        )
    return parsed


def _parse_utc_dt(val: Any) -> datetime:
    """Parse an Excel cell value (datetime or ISO string) into timezone-aware UTC."""
    dt = val if isinstance(val, datetime) else datetime.fromisoformat(str(val).strip())
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_migration_excel(source: Path | bytes) -> list[dict[str, Any]]:
    """Parse an Excel (.xlsx) sheet of VMware-to-OpenShift Virtualization migration windows."""
    wb = load_workbook(BytesIO(source) if isinstance(source, bytes) else source, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []
    headers = [str(h).strip().lower() for h in rows[0]]
    parsed: list[dict[str, Any]] = []
    for raw in rows[1:]:
        if not raw or not any(raw):
            continue
        item = dict(zip(headers, raw))
        cluster_name = item.get("cluster_name") or item.get("cluster")
        start_val = item.get("start_utc") or item.get("start") or item.get("migration_start")
        end_val = item.get("end_utc") or item.get("end") or item.get("migration_end")
        if not cluster_name or not start_val or not end_val:
            continue
        parsed.append(
            {
                "cluster_name": str(cluster_name).strip(),
                "region": str(item["region"]).strip() if item.get("region") else None,
                "source_platform": str(item.get("source_platform") or "vmware").strip(),
                "target_platform": str(item.get("target_platform") or "openshift_virtualization").strip(),
                "workload_name": str(item.get("workload_name") or item.get("workload") or "").strip() or None,
                "start_utc": _parse_utc_dt(start_val),
                "end_utc": _parse_utc_dt(end_val),
                "status": str(item.get("status") or "scheduled").strip().lower(),
                "notes": str(item.get("notes") or "").strip() or None,
                "source": "excel",
            }
        )
    return parsed


def seed_database(db: Session, shift_mode: str = "3_shifts") -> dict[str, int]:
    """Reset and seed 156 clusters, 4 engineers, Excel freeze windows, and sample memory."""
    db.execute(delete(SnowbridgeEvent))
    db.execute(delete(PlannedChange))
    db.execute(delete(ChangeRequest))
    db.execute(delete(FreezeWindow))
    db.execute(delete(MigrationWindow))
    db.execute(delete(EngineerRoster))
    db.execute(delete(Cluster))
    db.execute(delete(PlannerMemory))
    db.commit()

    # 1. Seed 156 clusters across regions with active/passive VM pairs
    clusters: list[Cluster] = []
    for region, country, tz, count in REGION_SPECS:
        for i in range(1, count + 1):
            name = f"{country.lower()}-eks-{i:03d}"
            vm_role = "none"
            vm_pair = None
            # Every 1st & 2nd cluster in a country are paired active/passive VM hosts
            if i % 6 == 1 and i + 1 <= count:
                vm_role = "active"
                vm_pair = f"{country.lower()}-eks-{i + 1:03d}"
            elif i % 6 == 2:
                vm_role = "passive"
                vm_pair = f"{country.lower()}-eks-{i - 1:03d}"
            k8s_ver = "1.29.4" if i % 3 == 0 else ("1.30.2" if i % 3 == 1 else "1.31.1")
            clusters.append(
                Cluster(
                    name=name,
                    region=region,
                    country=country,
                    timezone=tz,
                    k8s_version=k8s_ver,
                    argocd_app_set=f"gitops-{region.lower()}",
                    vm_role=vm_role,
                    vm_pair_cluster=vm_pair,
                    gitops_managed=True,
                    vm_gitops_managed=False,
                    metadata_json={"splunk_index": "k8s_inventory", "tier": "prod"},
                )
            )
    db.add_all(clusters)

    # 2. Seed 4 engineers
    shifts = (
        ["general", "general", "general", "general"]
        if shift_mode == "general"
        else ["shift_1", "shift_2", "shift_3", "shift_1"]
    )
    engineers = [
        EngineerRoster(
            name="Aarav Mehta",
            email="aarav@corp.local",
            category="platform",
            shift_mode=shift_mode,
            assigned_shift=shifts[0],
            timezone="Asia/Kolkata",
            max_concurrent_clusters=10,
        ),
        EngineerRoster(
            name="Priya Nair",
            email="priya@corp.local",
            category="releases",
            shift_mode=shift_mode,
            assigned_shift=shifts[1],
            timezone="Asia/Kolkata",
            max_concurrent_clusters=10,
        ),
        EngineerRoster(
            name="Rohan Iyer",
            email="rohan@corp.local",
            category="migration",
            shift_mode=shift_mode,
            assigned_shift=shifts[2],
            timezone="Asia/Kolkata",
            max_concurrent_clusters=10,
        ),
        EngineerRoster(
            name="Sneha Kulkarni",
            email="sneha@corp.local",
            category="automation",
            shift_mode=shift_mode,
            assigned_shift=shifts[3],
            timezone="Asia/Kolkata",
            max_concurrent_clusters=10,
        ),
    ]
    db.add_all(engineers)

    # 3. Generate & load Excel freeze windows
    excel_path = Path("fixtures/freeze_windows.xlsx")
    generate_sample_freeze_excel(excel_path)
    freeze_dicts = parse_freeze_excel(excel_path)
    for fd in freeze_dicts:
        db.add(FreezeWindow(**fd))

    # 4. Seed periodic memory lessons
    db.add_all(
        [
            PlannerMemory(
                memory_type="conflict_lesson",
                scope="global",
                summary="Never mix k8s-control-plane upgrade with MetalLB BGP config in the same window.",
                payload_json={"incompatible": ["k8s-control-plane", "metallb"]},
            ),
            PlannerMemory(
                memory_type="periodic_snapshot",
                scope="splunk_sync",
                summary="Synced 156 clusters from Splunk: 78 APAC, 28 EMEA, 50 AMER; 52 VM-paired clusters.",
                payload_json={"total_clusters": 156, "vm_paired": 52},
            ),
        ]
    )

    db.commit()
    return {
        "clusters": len(clusters),
        "engineers": len(engineers),
        "freeze_windows": len(freeze_dicts),
    }

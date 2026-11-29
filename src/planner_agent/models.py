"""PostgreSQL ORM models for clusters, freezes, changes, plans, shifts, and memory."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from planner_agent.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Cluster(Base):
    """Kubernetes cluster inventory synced from Splunk / fixtures."""

    __tablename__ = "clusters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    region: Mapped[str] = mapped_column(String(16), index=True)  # APAC, EMEA, AMER
    country: Mapped[str] = mapped_column(String(16), index=True)  # IN, HK, SG, UK, US, MX
    timezone: Mapped[str] = mapped_column(String(64))  # IANA timezone
    k8s_version: Mapped[str] = mapped_column(String(32))
    argocd_app_set: Mapped[str] = mapped_column(String(120), default="core-gitops")
    vm_role: Mapped[str] = mapped_column(String(16), default="none")  # none, active, passive
    vm_pair_cluster: Mapped[str | None] = mapped_column(String(120), nullable=True)
    gitops_managed: Mapped[bool] = mapped_column(Boolean, default=True)
    vm_gitops_managed: Mapped[bool] = mapped_column(Boolean, default=False)
    last_splunk_sync_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class FreezeWindow(Base):
    """Embargo, Service Protection, or Heightened Awareness windows (from Excel/Portal)."""

    __tablename__ = "freeze_windows"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    freeze_type: Mapped[str] = mapped_column(String(32), index=True)  # embargo, service_protection, heightened_awareness
    scope: Mapped[str] = mapped_column(String(16), default="global")  # global, region, cluster
    region: Mapped[str | None] = mapped_column(String(16), nullable=True)
    cluster_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    start_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    end_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    reason: Mapped[str] = mapped_column(Text)
    requires_exceptional_approval: Mapped[bool] = mapped_column(Boolean, default=True)
    source: Mapped[str] = mapped_column(String(32), default="excel")


class MigrationWindow(Base):
    """VMware to OpenShift Virtualization VM workload migration windows per cluster."""

    __tablename__ = "migration_windows"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cluster_name: Mapped[str] = mapped_column(String(120), index=True)
    region: Mapped[str | None] = mapped_column(String(16), nullable=True)
    source_platform: Mapped[str] = mapped_column(String(64), default="vmware")
    target_platform: Mapped[str] = mapped_column(String(64), default="openshift_virtualization")
    workload_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    start_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    end_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    status: Mapped[str] = mapped_column(String(24), default="scheduled")  # scheduled, in_progress, completed, cancelled
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(32), default="excel")


class ChangeRequest(Base):
    """Incoming change request: zero-day CVE, upgrade, or ad-hoc rollout."""

    __tablename__ = "change_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200))
    change_type: Mapped[str] = mapped_column(String(32), index=True)  # zero_day, upgrade, adhoc
    release_tag: Mapped[str] = mapped_column(String(120))
    component: Mapped[str] = mapped_column(String(80), default="k8s-control-plane")
    target_regions: Mapped[list[str]] = mapped_column(JSON, default=list)  # empty = all regions
    target_clusters: Mapped[list[str]] = mapped_column(JSON, default=list)  # empty = all in target_regions
    excluded_clusters: Mapped[list[str]] = mapped_column(JSON, default=list)  # clusters/patterns excluded from campaign
    deadline_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    priority: Mapped[str] = mapped_column(String(16), default="high")  # critical, high, medium
    exceptional_approval: Mapped[bool] = mapped_column(Boolean, default=False)
    requires_vm_coordination: Mapped[bool] = mapped_column(Boolean, default=False)
    incompatible_with: Mapped[list[str]] = mapped_column(JSON, default=list)
    mcp_rollout_expected: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    mcp_rollout_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(32), default="jenkins_email")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    plans: Mapped[list[PlannedChange]] = relationship(back_populates="change_request", cascade="all, delete-orphan")


class PlannedChange(Base):
    """Per-cluster scheduled change consumed by the Calendar UI and Snowbridge."""

    __tablename__ = "planned_changes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    change_request_id: Mapped[int] = mapped_column(ForeignKey("change_requests.id", ondelete="CASCADE"), index=True)
    cluster_id: Mapped[int] = mapped_column(ForeignKey("clusters.id", ondelete="CASCADE"), index=True)
    cluster_name: Mapped[str] = mapped_column(String(120), index=True)
    region: Mapped[str] = mapped_column(String(16), index=True)
    chg_number: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    snow_status: Mapped[str] = mapped_column(String(24), default="draft")  # draft, implement, review, exception, cancelled, completed
    scheduled_start_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    scheduled_end_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    assigned_engineer: Mapped[str | None] = mapped_column(String(80), nullable=True)
    shift_slot: Mapped[str] = mapped_column(String(24), default="general")
    human_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    human_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    plan_status: Mapped[str] = mapped_column(String(24), default="planned")  # planned, blocked, needs_exception, warning, cancelled
    warnings: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    ai_rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    change_request: Mapped[ChangeRequest] = relationship(back_populates="plans")


class EngineerRoster(Base):
    """Engineer roster supporting general shift or 3-shifts mode and workstream categories."""

    __tablename__ = "engineer_roster"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    email: Mapped[str] = mapped_column(String(120))
    category: Mapped[str] = mapped_column(String(32), default="general")  # general, migration, platform, automation, releases
    shift_mode: Mapped[str] = mapped_column(String(16), default="general")  # general, 3_shifts
    assigned_shift: Mapped[str] = mapped_column(String(16), default="general")  # general, shift_1, shift_2, shift_3
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata")
    max_concurrent_clusters: Mapped[int] = mapped_column(Integer, default=4)
    unavailable_dates: Mapped[list[str]] = mapped_column(JSON, default=list)  # YYYY-MM-DD (IST)


class PlannerMemory(Base):
    """Periodic and episodic memory for the LangGraph planner agent."""

    __tablename__ = "planner_memory"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    memory_type: Mapped[str] = mapped_column(String(40), index=True)  # periodic_snapshot, conflict_lesson, human_override_pattern
    scope: Mapped[str] = mapped_column(String(80), default="global")
    summary: Mapped[str] = mapped_column(Text)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SnowbridgeEvent(Base):
    """Audit log of Snowbridge CHG status change notifications."""

    __tablename__ = "snowbridge_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chg_number: Mapped[str] = mapped_column(String(32), index=True)
    old_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    new_status: Mapped[str] = mapped_column(String(24))
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    processed: Mapped[bool] = mapped_column(Boolean, default=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AdminSession(Base):
    """DB-backed admin session tokens (shared across workers and restarts)."""

    __tablename__ = "admin_sessions"

    token: Mapped[str] = mapped_column(String(128), primary_key=True)
    username: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class SchemaMigration(Base):
    """Tracks applied versioned schema migrations."""

    __tablename__ = "schema_migrations"

    version: Mapped[str] = mapped_column(String(64), primary_key=True)
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

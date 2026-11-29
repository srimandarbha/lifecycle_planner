"""Pydantic request schemas for the Lifecycle Planner API."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class PlannerRunRequest(BaseModel):
    title: str
    change_type: str = Field(pattern="^(zero_day|upgrade|adhoc)$")
    release_tag: str = ""
    component: str = "k8s-control-plane"
    target_regions: list[str] = Field(default_factory=list)
    target_clusters: list[str] = Field(default_factory=list)
    excluded_clusters: list[str] = Field(default_factory=list)
    deadline_utc: datetime | None = None
    priority: str = "high"
    exceptional_approval: bool = False
    requires_vm_coordination: bool = False
    mcp_rollout_expected: bool | None = None
    incompatible_with: list[str] = Field(default_factory=list)
    source: str = "jenkins_email"
    start_date_ist: str | None = None
    max_days: int = 14
    gitops_repo_path: str | None = None


class PlanPatchRequest(BaseModel):
    scheduled_start_utc: datetime | None = None
    scheduled_end_utc: datetime | None = None
    assigned_engineer: str | None = None
    human_notes: str | None = None
    human_locked: bool = True


class SnowbridgeWebhookRequest(BaseModel):
    chg_number: str
    new_status: str = Field(pattern="^(draft|implement|review|exception|cancelled|completed)$")
    notes: str | None = None


class ShiftModeRequest(BaseModel):
    shift_mode: str = Field(pattern="^(general|3_shifts)$")


class EngineerRosterUpsertRequest(BaseModel):
    name: str
    email: str
    category: str = Field("general", pattern="^(general|migration|platform|automation|releases)$")
    shift_mode: str = Field("3_shifts", pattern="^(general|3_shifts)$")
    assigned_shift: str = Field("shift_1", pattern="^(general|shift_1|shift_2|shift_3)$")
    timezone: str = "Asia/Kolkata"
    max_concurrent_clusters: int = Field(10, ge=1, le=100)
    unavailable_dates: list[str] = Field(default_factory=list)


class EngineerRosterPatchRequest(BaseModel):
    category: str | None = Field(None, pattern="^(general|migration|platform|automation|releases)$")
    shift_mode: str | None = Field(None, pattern="^(general|3_shifts)$")
    assigned_shift: str | None = Field(None, pattern="^(general|shift_1|shift_2|shift_3)$")
    max_concurrent_clusters: int | None = Field(None, ge=1, le=100)
    unavailable_dates: list[str] | None = None


class CampaignPatchRequest(BaseModel):
    excluded_clusters: list[str] | None = None
    add_excluded_clusters: list[str] = Field(default_factory=list)
    remove_excluded_clusters: list[str] = Field(default_factory=list)
    cancel_existing_plans: bool = True
    replan: bool = False
    start_date_ist: str | None = None
    max_days: int = 14


class PostponeDayRequest(BaseModel):
    date_ist: str  # YYYY-MM-DD
    region: str | None = None
    change_request_id: int | None = None
    min_days_forward: int = Field(1, ge=1, le=30)
    max_days_search: int = Field(14, ge=1, le=60)
    include_human_locked: bool = False


class PostponePlanRequest(BaseModel):
    target_date_ist: str | None = None  # YYYY-MM-DD; if omitted, finds next valid day
    min_days_forward: int = Field(1, ge=1, le=30)
    max_days_search: int = Field(14, ge=1, le=60)


class AdminLoginRequest(BaseModel):
    username: str
    password: str

---
name: cluster-change-planner
description: Plan zero-day patches, Kubernetes upgrades, and ad-hoc GitOps rollouts across 150+ multi-region clusters while honoring Embargo/Service Protection/Heightened Awareness freezes, active/passive VM pairing, IST regional maintenance windows, 4-engineer shift coverage, and human-locked calendar overrides.
---

# Cluster Change Planner Procedure

## 1. Mandatory Inputs
Before executing a planning run, collect:
1. **Change Trigger**: `change_type` (`zero_day`, `upgrade`, `adhoc`), `release_tag` (from Jenkins email/ArgoCD), `component` (e.g., `k8s-control-plane`, `metallb`, `wiz-operator`), and `priority`.
2. **Scope & Deadline**: `target_regions` (empty = global) or `target_clusters`, plus `deadline_utc` (mandatory for `zero_day` and `upgrade`).
3. **Approval Posture**: `exceptional_approval` (`true`/`false`) if a freeze window is active.
4. **Live Context (synced to PostgreSQL)**:
   - Cluster inventory & versions (via Splunk query / MCP or fixture sync)
   - Freeze windows (`embargo`, `service_protection`, `heightened_awareness`) from Excel/Portal
   - Existing `PlannedChange` rows (including `human_locked=true` overrides)
   - 4-engineer roster & current `shift_mode` (`general` or `3_shifts`)

## 2. Deterministic vs. Non-Deterministic Execution
- **Deterministic Nodes** (must never be left to LLM guesswork):
  1. `ingest_context`: Pull clusters, freezes, existing plans, roster, and Snowbridge statuses from PostgreSQL.
  2. `evaluate_targets`: Filter target regions/clusters and order `passive` VM clusters before `active` VM clusters (since VMs are NOT GitOps-managed).
  3. `schedule_and_check_conflicts`:
     - Convert regional windows from IST: APAC (`IN`/`HK`/`SG`) post 8:00 PM IST; EMEA (`UK`) & AMER (`US`/`MX`) in India morning hours (07:00-11:00 IST). Store all timestamps in UTC and convert to viewer IANA timezone on read.
     - Block any slot overlapping `embargo`, `service_protection`, or `heightened_awareness` unless `exceptional_approval=true`.
     - Prevent overlapping windows on paired `active`/`passive` VM clusters.
     - Detect breaking-change component mixing (e.g., `k8s-control-plane` + `metallb`) within +/- 2h on the same cluster.
     - **Human-Lock Invariant**: If `human_locked=true`, NEVER overwrite `scheduled_start_utc`, `scheduled_end_utc`, or `assigned_engineer`. Re-run conflict checks and attach `warnings` only.
  4. `persist_plan_and_memory`: Save `PlannedChange` rows and write a `periodic_snapshot` to `PlannerMemory`.
- **Non-Deterministic Node**:
  - `reason_and_summarize`: Synthesize executive risk rationale, exception justification, and shift-coverage recommendations.

## 3. Periodic Memory Usage
- **Splunk Inventory Snapshots** (`periodic_snapshot`): Track cluster count, K8s version drift, and VM pairing changes across runs.
- **Conflict Lessons** (`conflict_lesson`): Record component pairs that caused breaking changes or rollbacks.
- **Human Override Patterns** (`human_override_pattern`): Remember when operators lock specific clusters/days so future runs anticipate capacity or freeze exceptions.

## 4. Expected Output
- Per-cluster `PlannedChange` rows in PostgreSQL with `chg_number`, `snow_status` (`draft`/`implement`/`review`/`exception`), UTC + viewer-local times, `assigned_engineer`, `human_locked`, and structured `warnings`.

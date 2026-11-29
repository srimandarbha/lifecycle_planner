# Cluster Change Planner Agent — Portable Rebuild Blueprint

Use this single Markdown specification to rebuild the entire **Cluster Change Planner Agent** application from scratch on another machine (e.g., in VS Code with Fable 5.2) without copying source files or using GitHub.

---

## How to Rebuild in VS Code (Fable 5.2)

1. Create an empty project folder (e.g., `planner_agent`) and copy **only this `BLUEPRINT.md` file** into it.
2. Ensure local PostgreSQL is running on `localhost:5432` with user `postgres`, password `postgres`, and database `planner` (or set `DATABASE_URL`).
3. Open the folder in VS Code and paste this prompt into Fable 5.2:

> Read `BLUEPRINT.md` in the workspace root and implement the complete application in `src/planner_agent/`, `scripts/run_local.sh`, `pyproject.toml`, and `tests/test_planner.py`. Follow every model, rule, LangGraph node, API endpoint, and UI feature specified in `BLUEPRINT.md`. After writing the files, run `pytest` against PostgreSQL and fix any failures until all tests pass.

---

## 1. Tech Stack & Project Layout

- **Python**: `>=3.14` (managed with `uv`)
- **Dependencies (`pyproject.toml`)**:
  - `fastapi`, `uvicorn[standard]`, `pydantic`, `python-multipart`
  - `sqlalchemy`, `psycopg[binary]`
  - `langgraph`, `langchain-core`
  - `openpyxl`, `httpx`, `requests`, `pytest`
- **Directory Structure**:
  - `pyproject.toml`
  - `scripts/run_local.sh`
  - `scripts/seed_db.py`
  - `src/planner_agent/__init__.py`
  - `src/planner_agent/config.py`
  - `src/planner_agent/db.py`
  - `src/planner_agent/models.py`
  - `src/planner_agent/fixtures.py`
  - `src/planner_agent/gitops.py`
  - `src/planner_agent/rules.py`
  - `src/planner_agent/agent.py`
  - `src/planner_agent/schemas.py`
  - `src/planner_agent/deps.py`
  - `src/planner_agent/api.py` (slim entrypoint mounting routers)
  - `src/planner_agent/routers/` (`auth.py`, `campaigns.py`, `plans.py`, `admin_data.py`)
  - `src/planner_agent/static/index.html`
  - `src/planner_agent/static/app.js`
  - `src/planner_agent/static/styles.css`
  - `tests/test_planner.py`

---

## 2. Configuration & Database (`config.py`, `db.py`, `scripts/run_local.sh`)

- `DATABASE_URL` in `config.py`: reads `os.getenv("DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/planner")`.
- `scripts/run_local.sh`:
  - Exports `DATABASE_URL="${DATABASE_URL:-postgresql+psycopg://postgres:postgres@localhost:5432/planner}"` (does **not** run `initdb` or `pg_ctl`).
  - Starts `uv run uvicorn planner_agent.api:app --host 127.0.0.1 --port 8000`.
- `db.py`:
  - Creates SQLAlchemy `engine = create_engine(DATABASE_URL, pool_pre_ping=True)` and `SessionLocal`.
  - `init_db()` calls `Base.metadata.create_all(bind=engine)`, runs versioned idempotent schema migrations recorded in `schema_migrations`, and creates the PostgreSQL `chg_number_seq` sequence for multi-worker atomic `CHG` allocation.
- **Regional Windows (`REGIONAL_WINDOWS` in `config.py`)** in `Asia/Kolkata` (IST):
  - `APAC` (IN/HK/SG): `start_hour_ist=20`, `duration_hours=4` (`20:00–00:00 IST`)
  - `EMEA` (UK): `start_hour_ist=7`, `duration_hours=4` (`07:00–11:00 IST`)
  - `AMER` (US/MX): `start_hour_ist=7`, `duration_hours=4` (`07:00–11:00 IST`)
- **Incompatible Pairs (`INCOMPATIBLE_PAIRS`)**:
  - `{k8s-control-plane, metallb}`, `{k8s-control-plane, ingress-nginx}`, `{upgrade, metallb}`, `{upgrade, wiz-operator}`
- **Shift Definitions (`SHIFT_DEFINITIONS`)**:
  - `general`: `general` (`09:00–18:00 IST`)
  - `3_shifts`: `shift_1` (`06:00–14:00 IST`), `shift_2` (`14:00–22:00 IST`), `shift_3` (`22:00–06:00 IST`)

---

## 3. PostgreSQL ORM Models (`models.py`)

1. **`Cluster`** (`clusters`): `id`, `name` (unique), `region` (`APAC|EMEA|AMER`), `country`, `timezone` (IANA), `k8s_version`, `argocd_app_set`, `vm_role` (`none|active|passive`), `vm_pair_cluster`, `gitops_managed`, `vm_gitops_managed`, `last_splunk_sync_at`, `metadata_json`.
2. **`FreezeWindow`** (`freeze_windows`): `id`, `freeze_type` (`embargo|service_protection|heightened_awareness`), `scope` (`global|region|cluster`), `region`, `cluster_name`, `start_utc`, `end_utc`, `reason`, `requires_exceptional_approval`, `source`.
3. **`MigrationWindow`** (`migration_windows`): `id`, `cluster_name`, `region`, `source_platform` (default `vmware`), `target_platform` (default `openshift_virtualization`), `workload_name`, `start_utc`, `end_utc`, `status` (`scheduled|in_progress|completed|cancelled`), `notes`, `source`.
4. **`ChangeRequest`** (`change_requests`): `id`, `title`, `change_type` (`zero_day|upgrade|adhoc`), `release_tag`, `component`, `target_regions` (JSON list), `target_clusters` (JSON list), `excluded_clusters` (JSON list supporting `*` wildcards via `fnmatch`), `deadline_utc`, `priority`, `exceptional_approval`, `requires_vm_coordination`, `incompatible_with` (JSON list), `mcp_rollout_expected` (bool nullable), `mcp_rollout_reason` (text nullable), `source`, `created_at`.
5. **`PlannedChange`** (`planned_changes`): `id`, `change_request_id` (FK), `cluster_id` (FK), `cluster_name`, `region`, `chg_number` (unique), `snow_status` (`draft|implement|review|exception|cancelled|completed`), `scheduled_start_utc`, `scheduled_end_utc`, `assigned_engineer`, `shift_slot`, `human_locked`, `human_notes`, `plan_status` (`planned|blocked|needs_exception|warning|cancelled`), `warnings` (JSON list), `ai_rationale`, `updated_at`.
6. **`EngineerRoster`** (`engineer_roster`): `id`, `name` (unique), `email`, `category` (`general|migration|platform|automation|releases`), `shift_mode` (`general|3_shifts`), `assigned_shift` (`general|shift_1|shift_2|shift_3`), `timezone`, `max_concurrent_clusters`, `unavailable_dates` (JSON list of `YYYY-MM-DD` IST strings).
7. **`PlannerMemory`** (`planner_memory`): `id`, `memory_type` (`periodic_snapshot|conflict_lesson|human_override_pattern`), `scope`, `summary`, `payload_json`, `created_at`.
8. **`SnowbridgeEvent`** (`snowbridge_events`): `id`, `chg_number`, `old_status`, `new_status`, `payload_json`, `processed`, `received_at`.
9. **`AdminSession`** (`admin_sessions`): `token` (PK), `username`, `created_at`, `expires_at` (DB-backed sessions shared across workers/restarts).
10. **`SchemaMigration`** (`schema_migrations`): `version` (PK), `applied_at`.

---

## 4. Fixtures & Excel Parsers (`fixtures.py`)

- `parse_freeze_excel(source: Path | bytes)`: Parses `.xlsx` freeze sheets into normalized UTC `FreezeWindow` dicts.
- `parse_migration_excel(source: Path | bytes)`: Parses `.xlsx` VMware-to-OpenShift Virtualization migration sheets (accepting flexible headers: `cluster_name`/`cluster`, `start_utc`/`start`/`migration_start`, `end_utc`/`end`/`migration_end`, `region`, `workload_name`/`workload`, `status`, `notes`).
- `seed_database(db, shift_mode="3_shifts")`: Seeds 156 clusters across `IN` (36), `HK` (24), `SG` (18), `UK` (28), `US` (32), `MX` (18) with active/passive VM pairs, 4 categorized engineers (`platform`, `releases`, `migration`, `automation`), and sample freeze windows from `fixtures/freeze_windows.xlsx`.

---

## 5. Deterministic Rules (`rules.py`)

- `compute_regional_window_utc(region, day_ist)`: Converts regional IST window to UTC.
- `check_regional_off_time(cluster, start_utc, end_utc)`: Emits blocking `regional_off_time` warning if the window falls outside `REGIONAL_WINDOWS[cluster.region]`.
- `check_migration_conflicts(cluster, start_utc, end_utc, migrations)`: Emits blocking `vm_migration_active` warning if any non-completed, non-cancelled `MigrationWindow` overlaps on that cluster.
- `check_freeze_conflicts(cluster, start_utc, end_utc, freezes, exceptional_approval)`: Checks `embargo`, `service_protection`, `heightened_awareness` (blocking unless `exceptional_approval=True`).
- `check_vm_pair_conflict(...)`: Prevents overlapping windows on paired active/passive VM clusters and warns if active is scheduled before passive.
- `check_mixing_conflicts(...)`: Flags breaking-change component mixing within +/- 2h on the same cluster.
- `assign_engineer_for_window(start_utc, roster, shift_mode, load_counter)`: Filters engineers by matching shift and excludes anyone whose `unavailable_dates` contains that IST date; picks the least-loaded engineer.
- `evaluate_plan_warnings(...)`: Re-evaluates all deterministic checks (used when human-locking or patching plans).

---

## 6. LangGraph Planner Workflow (`agent.py`)

Compile a `StateGraph(PlannerState)` with 5 nodes:
1. **`ingest_context`**: Loads `ChangeRequest`, `Cluster`s, `FreezeWindow`s, `MigrationWindow`s, `PlannedChange`s, `EngineerRoster`, and all `ChangeRequest`s; also runs `inspect_release_tag(req.release_tag)` from `gitops.py` (when `release_tag` is non-empty and `GITOPS_REPO_PATH` or `gitops_repo_path` is provided) to inspect `components/`, `groups/`, `clusters/` YAML `kind:` changes for `MachineConfig`, `MachineConfigPool`, `KubeletConfig`, `ContainerRuntimeConfig`, or `ClusterVersion`.
2. **`evaluate_targets`**: Filters by `target_regions`, `target_clusters`, excludes any cluster matching `excluded_clusters` (`fnmatch`), and sorts `passive` -> `none` -> `active`.
3. **`schedule_and_check_conflicts`**:
   - Preserves `human_locked=True` plans (updates warnings only).
   - Searches up to `max_days` for a window with zero blocking warnings (`regional_off_time`, `vm_migration_active`, `freeze_*`, `vm_pair_overlap`, `breaking_change_mix`, `deadline_missed`).
   - **Strict Gate**: If no valid window exists (e.g., blocked by migration, freeze, or off-time), **do not create a `PlannedChange`**; append to `skipped_clusters`.
4. **`reason_and_summarize`**:
   - Classifies changes into **MCP (MachineConfigPool) rollout expected** vs **MCP rollout not expected** using priority: manual `mcp_rollout_expected` override → GitOps tag inspection → component/title heuristics (`k8s-control-plane`, `upgrade`, `machine-config`, `kubelet`, `kernel`, `rhcos` vs `metallb`, `ingress-nginx`, `wiz-operator`, `adhoc`).
   - Calls an OpenAI-compatible `/chat/completions` endpoint via `httpx` when `VELONA_API_KEY` (or `OPENAI_API_KEY`) is set (with optional `OPENAI_BASE_URL` and `OPENAI_MODEL`), falling back cleanly to deterministic analysis if unset or offline.
5. **`persist_plan_and_memory`**: Saves `PlannedChange` rows, updates `mcp_rollout_expected` / `mcp_rollout_reason` on `ChangeRequest`, and writes a `PlannerMemory` snapshot.

---

## 7. FastAPI Endpoints (`api.py`)

- `GET /`, `GET /api/health`, `POST /api/fixtures/seed`
- `POST /api/auth/login`, `GET /api/auth/me`, `POST /api/auth/logout` (`ADMIN_USERNAME`/`ADMIN_PASSWORD` env vars, defaulting to `admin`/`admin`; `require_admin` dependency enforces `X-Admin-Token` on all mutating `POST`/`PATCH`/`DELETE` endpoints, leaving `GET` endpoints read-only)
- `GET /api/clusters`
- `GET /api/freezes`, `POST /api/freezes/upload-excel`
- `GET /api/migrations`, `POST /api/migrations/upload-excel`
- `POST /api/planner/run` (deduplicates/re-plans if an active campaign with matching `(title, component, release_tag)` already exists), `GET /api/planner/mcp-analysis`, `GET /api/gitops/inspect`
- `GET /api/campaigns`, `GET /api/campaigns/export-excel` (supports optional `?campaign_id=` to export a selected campaign), `PATCH /api/campaigns/{campaign_id}`, `DELETE /api/campaigns/{campaign_id}` (admin-only cancel campaign)
- `GET /api/calendar` (supports `?timezone=` IANA conversion & `?region=`)
- `PATCH /api/plans/{plan_id}` (human edit & lock), `DELETE /api/plans/{plan_id}`
- `POST /api/plans/{plan_id}/postpone` (moves a single CHG plan to `target_date_ist` or the next valid conflict-free, engineer-covered window)
- `POST /api/plans/postpone-day` (moves eligible plans on an IST date to the next valid conflict-free, engineer-covered window)
- `POST /api/snowbridge/webhook`
- `GET /api/shifts/coverage`, `POST /api/shifts/mode`
- `GET /api/shifts/roster`, `POST /api/shifts/roster`, `PATCH /api/shifts/roster/{engineer_id}`, `DELETE /api/shifts/roster/{engineer_id}`
- `GET /api/memory`

---

## 8. Web UI (`static/index.html`, `static/app.js`, `static/styles.css`)

- **Header**: **Lifecycle Planner** title, viewer IANA timezone selector, and region filter (seeding is done via `uv run python scripts/seed_db.py`, not a UI button).
- **Navigation & Default View**: Top tabs switch between **Calendar View** (default read-only view for non-admin users) and **Management** (gated by Admin login), with a live **scrolling ticker banner** showing the next upcoming plan (`chg_number`, cluster, countdown), active plan warning counts, and deadline compliance status.
- **Calendar View**:
  - **Read-only for non-admin users**: Month Grid, Agenda List, and Active Campaigns (management list showing only active campaigns with progress bar and deadline breach status) views, timezone/region filters, and read-only CHG detail modal (no campaign creation, exclusion editing, plan locking, Snowbridge transitions, or postponement).
  - **Admin-only controls** (visible once signed in as Admin): **+ New Campaign** modal (optional `release_tag`, unified **Node Impact / MCP Rollout** selector, `excluded_clusters`), **Edit Campaign Exclusions** modal, Preset buttons (`Zero-Day CVE`, `K8s Upgrade`, `MetalLB Ad-Hoc`), and CHG modal edit buttons (**Save & Lock Schedule**, Snowbridge transitions, **Postpone Plan**).
  - Sidebar cards for **4-Engineer Shift Coverage**, **Active Freezes**, and **Periodic Memory**.
- **Management Tab (Admin Login Required)**:
  - **Switch Shift Mode**, **Manage Roster & Categories** modal (add/edit engineers, categories, shifts, off-dates)
  - **Upload Freeze Excel** & **Upload Migration Excel** buttons

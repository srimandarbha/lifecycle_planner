#!/usr/bin/env bash
set -euo pipefail

export DATABASE_URL="${DATABASE_URL:-postgresql+psycopg://postgres:postgres@localhost:5432/planner}"

echo "Starting Cluster Change Planner UI at http://127.0.0.1:8000"
uv run uvicorn planner_agent.api:app --host 127.0.0.1 --port 8000

"""Cluster Change Planner Agent package."""

import uvicorn


def main() -> None:
    """Run the local 3-tier FastAPI + LangGraph + Calendar UI server."""
    uvicorn.run("planner_agent.api:app", host="127.0.0.1", port=8000, reload=False)

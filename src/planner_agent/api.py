"""FastAPI application entrypoint for the Lifecycle Planner & Calendar UI."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from planner_agent.config import ADMIN_PASSWORD
from planner_agent.db import init_db
from planner_agent.routers import admin_data, auth, campaigns, plans

logger = logging.getLogger("planner_agent")
STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    if ADMIN_PASSWORD == "admin":
        logger.warning("ADMIN_PASSWORD is using the default 'admin'. Set ADMIN_PASSWORD in production.")
    yield


app = FastAPI(title="Lifecycle Planner", version="0.1.0", lifespan=lifespan)
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

app.include_router(auth.router)
app.include_router(campaigns.router)
app.include_router(plans.router)
app.include_router(admin_data.router)


@app.get("/")
def serve_ui() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Calendar UI not found")
    return FileResponse(index_path)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}

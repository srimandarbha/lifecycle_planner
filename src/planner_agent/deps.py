"""Shared FastAPI dependencies (DB-backed admin session verification)."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session

from planner_agent.db import get_db
from planner_agent.models import AdminSession
from planner_agent.rules import ensure_utc


def is_valid_admin_token(db: Session, token: str | None) -> bool:
    """Verify an admin session token against the database and expire stale sessions."""
    if not token:
        return False
    sess = db.get(AdminSession, token)
    if not sess:
        return False
    if ensure_utc(sess.expires_at) <= datetime.now(timezone.utc):
        db.delete(sess)
        db.commit()
        return False
    return True


def require_admin(
    x_admin_token: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> str:
    """FastAPI dependency enforcing DB-backed admin authentication on mutating endpoints."""
    if not is_valid_admin_token(db, x_admin_token):
        raise HTTPException(status_code=401, detail="Admin authentication required")
    return x_admin_token or ""

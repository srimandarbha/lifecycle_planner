"""Admin authentication endpoints backed by PostgreSQL sessions."""

from __future__ import annotations

import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import delete
from sqlalchemy.orm import Session

from planner_agent.config import ADMIN_PASSWORD, ADMIN_USERNAME
from planner_agent.db import get_db
from planner_agent.deps import is_valid_admin_token
from planner_agent.models import AdminSession
from planner_agent.schemas import AdminLoginRequest

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login")
def admin_login(payload: AdminLoginRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    if not (
        hmac.compare_digest(payload.username, ADMIN_USERNAME)
        and hmac.compare_digest(payload.password, ADMIN_PASSWORD)
    ):
        raise HTTPException(status_code=401, detail="Invalid admin credentials")

    now = datetime.now(timezone.utc)
    db.execute(delete(AdminSession).where(AdminSession.expires_at <= now))
    token = secrets.token_urlsafe(24)
    db.add(
        AdminSession(
            token=token,
            username=payload.username,
            created_at=now,
            expires_at=now + timedelta(hours=24),
        )
    )
    db.commit()
    return {"authenticated": True, "username": payload.username, "token": token}


@router.get("/me")
def admin_me(
    x_admin_token: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return {"authenticated": is_valid_admin_token(db, x_admin_token)}


@router.post("/logout")
def admin_logout(
    x_admin_token: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if x_admin_token:
        sess = db.get(AdminSession, x_admin_token)
        if sess:
            db.delete(sess)
            db.commit()
    return {"authenticated": False}

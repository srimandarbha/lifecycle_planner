"""SQLAlchemy database engine, session factory, and initialization."""

from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from planner_agent.config import DATABASE_URL


class Base(DeclarativeBase):
    """Base ORM class."""


if not DATABASE_URL.startswith("postgresql"):
    raise RuntimeError(f"Only PostgreSQL is supported; got DATABASE_URL={DATABASE_URL!r}")

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Create tables, apply versioned column/sequence migrations, and record migration versions."""
    import planner_agent.models as models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    inspector = inspect(engine)

    with engine.begin() as conn:
        applied = set(conn.execute(text("SELECT version FROM schema_migrations")).scalars().all())

        def record(ver: str) -> None:
            if ver not in applied:
                conn.execute(
                    text("INSERT INTO schema_migrations (version, applied_at) VALUES (:v, CURRENT_TIMESTAMP)"),
                    {"v": ver},
                )
                applied.add(ver)

        if inspector.has_table("change_requests"):
            existing_cols = {col["name"] for col in inspector.get_columns("change_requests")}
            if "mcp_rollout_expected" not in existing_cols:
                conn.execute(text("ALTER TABLE change_requests ADD COLUMN mcp_rollout_expected BOOLEAN"))
            if "mcp_rollout_reason" not in existing_cols:
                conn.execute(text("ALTER TABLE change_requests ADD COLUMN mcp_rollout_reason TEXT"))
            if "excluded_clusters" not in existing_cols:
                conn.execute(text("ALTER TABLE change_requests ADD COLUMN excluded_clusters JSON"))
        record("001_change_requests_mcp_and_exclusions")

        if inspector.has_table("engineer_roster"):
            eng_cols = {col["name"] for col in inspector.get_columns("engineer_roster")}
            if "category" not in eng_cols:
                conn.execute(text("ALTER TABLE engineer_roster ADD COLUMN category VARCHAR(32) DEFAULT 'general'"))
            if "unavailable_dates" not in eng_cols:
                conn.execute(text("ALTER TABLE engineer_roster ADD COLUMN unavailable_dates JSON"))
        record("002_engineer_roster_category_and_off_dates")

        conn.execute(text("CREATE SEQUENCE IF NOT EXISTS chg_number_seq START WITH 10001"))
        rows = conn.execute(text("SELECT chg_number FROM planned_changes")).scalars().all()
        max_num = 10000
        for chg in rows:
            if chg and chg.startswith("CHG"):
                digits = "".join(ch for ch in chg if ch.isdigit())
                if digits:
                    max_num = max(max_num, int(digits))
        conn.execute(text("SELECT setval('chg_number_seq', :m, true)"), {"m": max_num})
        record("003_pg_chg_sequence_and_admin_sessions")

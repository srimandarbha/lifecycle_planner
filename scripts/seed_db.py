"""CLI script to seed the database with initial clusters, engineers, and sample freeze windows."""

from __future__ import annotations

import argparse

from planner_agent.db import SessionLocal, init_db
from planner_agent.fixtures import seed_database


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed Lifecycle Planner database.")
    parser.add_argument(
        "--shift-mode",
        choices=("general", "3_shifts"),
        default="3_shifts",
        help="Initial shift mode for the seeded engineer roster (default: 3_shifts).",
    )
    args = parser.parse_args()

    init_db()
    with SessionLocal() as db:
        counts = seed_database(db, shift_mode=args.shift_mode)
    print(f"Seeded database (shift_mode={args.shift_mode}): {counts}")


if __name__ == "__main__":
    main()

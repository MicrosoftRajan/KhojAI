"""Delete auth_events and question usage older than the retention window (default 90 days).

The application role cannot delete audit rows (auth_events is append-only for it), so this
runs with the migrator credentials, e.g. from the image:

    docker compose -f infrastructure/docker-compose.yml run --rm migrate \
        python scripts/purge_auth_events.py --days 90

Expired auth sessions/refresh tokens are also removed once past their absolute expiry plus
the same window, so refresh-token hashes are not retained indefinitely.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text

from app.db.migration_settings import MigrationSettings

MIN_DAYS = 30


async def purge(days: int) -> dict[str, int]:
    cutoff = datetime.now(UTC) - timedelta(days=days)
    engine = MigrationSettings().create_engine()
    try:
        async with engine.begin() as conn:
            events = await conn.execute(
                text("DELETE FROM auth_events WHERE created_at < :c"), {"c": cutoff}
            )
            sessions = await conn.execute(
                text("DELETE FROM auth_sessions WHERE absolute_expires_at < :c"), {"c": cutoff}
            )
            asked = await conn.execute(
                text("DELETE FROM ask_requests WHERE created_at < :c"), {"c": cutoff}
            )
        return {
            "auth_events": events.rowcount,
            "auth_sessions": sessions.rowcount,
            "ask_requests": asked.rowcount,
        }
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=90)
    args = parser.parse_args()
    if args.days < MIN_DAYS:
        parser.error(f"--days must be >= {MIN_DAYS}")
    counts = asyncio.run(purge(args.days))
    print(" ".join(f"{k}={v}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

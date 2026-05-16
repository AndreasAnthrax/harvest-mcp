"""Full live poll smoke. REQUIRES Stage 2.1 setup.sh has been run (Postgres
+ pgvector + harvest schema), AND YOUTUBE_API_KEY is set, AND PolyLLM is up.

Seeds 5 hand-picked channels, runs the poll loop once, prints the per-channel
summary plus a sample harvest_trends-style query against the snapshot data.

    cd ~/Documents/Claude/Projects/CLAUDE_TO_JARVIS/work/proposed/harvest-build
    python scripts/smoke_poll.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# sys.path setup
HERE = Path(__file__).resolve().parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
POLYLLM_ROOT = Path(os.environ.get(
    "POLYLLM_ROOT", "/Users/andydominguez/Agent_Generator/mcp/polyllm",
))
if str(POLYLLM_ROOT) not in sys.path:
    sys.path.insert(0, str(POLYLLM_ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(HERE / ".env")
except ImportError:
    pass

from db.connection import conn
from pollers import channel_poll, seed

# 5 hand-picked channels: mix of subs sizes, all shorts-heavy, all English.
HAND_PICKED = [
    "@MrBeast",
    "@MarkRober",
    "@MattRife",
    "@dudeperfect",
    "@PeterMcKinnon",  # verified-existing creator with shorts
]


def main() -> int:
    if not os.environ.get("YOUTUBE_API_KEY"):
        print("ERROR: YOUTUBE_API_KEY not set", file=sys.stderr)
        return 1

    print("=== Step 1: seed 5 channels ===")
    summary = seed.add_channels_bulk(HAND_PICKED)
    print(json.dumps(summary, indent=2, default=str))
    if summary["ok"] == 0:
        print("\nall channels failed to seed — aborting", file=sys.stderr)
        return 2
    if summary["failed"]:
        print(f"\n{summary['failed']} channel(s) failed to seed; "
              f"continuing with {summary['ok']} successful seeds")

    print("\n=== Step 2: poll all active channels ===")
    channel_poll.setup_logging()
    poll_summary = channel_poll.poll_all_channels()
    print(json.dumps(poll_summary, indent=2, default=str))

    print("\n=== Step 3: peek at velocity (no harvest_trends() yet — manual query) ===")
    with conn() as c:
        with c.cursor() as cur:
            cur.execute("""
                SELECT v.video_id, v.title, MAX(s.view_count) AS views
                FROM videos v
                JOIN video_snapshots s ON s.video_id = v.video_id
                GROUP BY v.video_id, v.title
                ORDER BY views DESC NULLS LAST
                LIMIT 10
            """)
            for row in cur.fetchall():
                print(f"  {row['video_id']:14}  views={row['views'] or 0:>10,}  "
                      f"{row['title'][:60]}")

    return 0


if __name__ == "__main__":
    sys.exit(main())

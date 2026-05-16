"""End-to-end smoke for the 6 MCP tools. Assumes smoke_poll.py has
already populated the DB with at least one channel + snapshots."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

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
import tools


def show(label: str, data) -> None:
    print(f"\n=== {label} ===")
    print(json.dumps(data, indent=2, default=str)[:2000])


def main() -> int:
    with conn() as c:
        # 1. harvest_trends
        out = tools.harvest_trends(c, metric="views_24h", limit=5)
        show(f"harvest_trends(metric='views_24h', limit=5) -> {len(out)} rows", out)

        # 2. harvest_recent_uploads  (within_hours=720 = 30d to be safe for first run)
        out = tools.harvest_recent_uploads(c, within_hours=720, min_views=1_000_000)
        show(f"harvest_recent_uploads(within_hours=720, min_views=1M) -> {len(out)} rows", out[:3])

        # 3. harvest_similar_channels — use MrBeast as seed
        out = tools.harvest_similar_channels(c, seed_channel_id="UCX6OQ3DkcsbYNE6H8uQQuVA", limit=5)
        show(f"harvest_similar_channels(seed=MrBeast, limit=5) -> {len(out)} rows", out)

        # 4. harvest_add_channel — idempotent re-add of MrBeast
        out = tools.harvest_add_channel(c, "@MrBeast")
        show("harvest_add_channel('@MrBeast') -> idempotent re-add", out)

        # 5. harvest_channel_detail — MrBeast
        out = tools.harvest_channel_detail(c, "UCX6OQ3DkcsbYNE6H8uQQuVA")
        # Trim recent_videos for display
        if "recent_videos" in out and len(out["recent_videos"]) > 3:
            out["recent_videos"] = out["recent_videos"][:3] + [f"... ({len(out['recent_videos'])-3} more)"]
        show("harvest_channel_detail('UCX6OQ3DkcsbYNE6H8uQQuVA')", out)

        # 6. harvest_log_clip_performance — fake CLIPPER feedback
        # Pick a real video_id from the DB so the FK constraint is satisfied
        with c.cursor() as cur:
            cur.execute("SELECT video_id FROM videos LIMIT 1")
            sample = cur.fetchone()
        if sample:
            vid = sample["video_id"]
            out = tools.harvest_log_clip_performance(
                c, video_id=vid, supoclip_task_id="smoke-test-001",
                render_status="success", clip_count=3,
            )
            show(f"harvest_log_clip_performance(video={vid}, status=success, clip_count=3)", out)

            # Verify channel_score got refreshed
            with c.cursor() as cur:
                cur.execute("SELECT * FROM channel_score")
                rows = list(cur.fetchall())
            show(f"channel_score after refresh -> {len(rows)} rows", rows)

    print("\nOK — all 6 tools round-tripped against live DB.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

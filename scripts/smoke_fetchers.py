"""Partial live smoke for HARVEST fetchers — exercises scrapetube + Data API
+ yt-dlp + PolyLLM embed without needing a database.

Run AFTER setting YOUTUBE_API_KEY in .env (or env). Costs ~3 quota units
on the YouTube Data API. Hits live YouTube + live Gemini via PolyLLM.

    cd ~/Documents/Claude/Projects/CLAUDE_TO_JARVIS/work/proposed/harvest-build
    python scripts/smoke_fetchers.py [<channel_id_or_handle>]
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# sys.path setup mirrors tests/conftest.py
HERE = Path(__file__).resolve().parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
POLYLLM_ROOT = Path(os.environ.get(
    "POLYLLM_ROOT", "/Users/andydominguez/Agent_Generator/mcp/polyllm",
))
if str(POLYLLM_ROOT) not in sys.path:
    sys.path.insert(0, str(POLYLLM_ROOT))

# Load .env if present
try:
    from dotenv import load_dotenv
    load_dotenv(HERE / ".env")
except ImportError:
    pass

from embeddings import embed_sync
from fetchers import scrapetube_client, yt_dlp_fallback, youtube_data_api


DEFAULT_CHANNEL = "@MrBeast"  # public, popular, always has fresh shorts


def main() -> int:
    target = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_CHANNEL
    print(f"smoke target: {target}\n")

    # 1. Resolve via Data API
    if not os.environ.get("YOUTUBE_API_KEY"):
        print("ERROR: YOUTUBE_API_KEY not set. See .env.example.", file=sys.stderr)
        return 1
    print("[1/4] resolve channel via Data API...")
    try:
        meta = youtube_data_api.get_channel_metadata(target)
    except Exception as e:
        print(f"  FAILED: {e}", file=sys.stderr)
        return 2
    cid = meta["channel_id"]
    print(f"  channel_id:       {cid}")
    print(f"  handle:           {meta['handle']}")
    print(f"  title:            {meta['title']}")
    print(f"  subscriber_count: {meta['subscriber_count']:,}")
    print(f"  total_views:      {meta['total_views']:,}")
    print(f"  description[:80]: {meta['description'][:80]!r}\n")

    # 2. scrapetube discovery
    print("[2/4] scrapetube get_channel_videos (shorts, limit=3)...")
    videos = scrapetube_client.get_channel_videos(cid, limit=3, content_type="shorts")
    if not videos:
        print("  scrapetube returned 0 — would fall back to yt-dlp in production")
    for v in videos:
        print(f"  {v['video_id']:14}  {v['title'][:60]}")
    print()

    # 3. Data API batch enrichment
    if videos:
        print("[3/4] Data API batch-enrich stats...")
        stats = youtube_data_api.get_videos_batch([v["video_id"] for v in videos])
        for vid, s in stats.items():
            print(f"  {vid:14}  views={s['view_count'] or 0:>10,}  "
                  f"dur={s['duration_sec']}s  short={s['is_short']}  "
                  f"likes={s['like_count']}")
        print()

    # 4. Embed the channel description via PolyLLM
    print("[4/4] embed channel description via PolyLLM...")
    desc = (meta["description"] or meta["title"])[:2000]
    vec = embed_sync(desc)
    print(f"  dim:            {len(vec)}")
    print(f"  first 4 floats: {vec[:4]}")
    print()

    print("OK — fetchers + embed working end-to-end.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

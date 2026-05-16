"""Generate a 50-channel seed proposal for Andy to review.

Pulls high-view recent shorts via YouTube Data API search.list (diverse
queries for variety), filters to subscriber_count < 5M and English-leaning,
scores by engagement ratio (recent_video_views / subscriber_count), and
writes the top 50 to ../proposed/harvest-seed-channels.md.

Quota: ~400 units total (4 × 100 for search + a couple of channels batches).
"""

from __future__ import annotations

import os
import sys
from collections import defaultdict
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

from googleapiclient.discovery import build

API_KEY = os.environ.get("YOUTUBE_API_KEY")
if not API_KEY:
    print("YOUTUBE_API_KEY not set", file=sys.stderr)
    sys.exit(1)

# Channels we already have — exclude from the proposal so we don't re-add.
ALREADY_TRACKED = {
    "UCX6OQ3DkcsbYNE6H8uQQuVA",  # MrBeast
    "UCY1kMZp36IQSyNx_9h4mpCg",  # Mark Rober
    "UCHbLXWasH7lfRc3X0ftPHfQ",  # Matt Rife
    "UCRijo3ddMTht_IHyNSNXpNQ",  # Dude Perfect
    "UC3DkFux8Iv-aYnTRWzwaiBA",  # Peter McKinnon
}

MAX_SUBS = 5_000_000
MIN_SUBS = 10_000  # filter out very small channels (low-confidence signal)
TARGET_COUNT = 50

# Diverse search queries to get variety — each returns 50 videos.
SEARCH_QUERIES = [
    {"q": "shorts", "regionCode": "US"},
    {"q": "viral", "regionCode": "US"},
    {"q": "challenge", "regionCode": "US"},
    {"q": "tutorial", "regionCode": "US"},
]


def collect_candidate_channels(yt) -> dict[str, dict]:
    """Run multiple search.list calls, aggregate unique channels with their
    best (highest-view) sample video for the engagement-ratio score."""
    candidates: dict[str, dict] = {}  # channel_id -> {top_video_id, top_video_views_estimate}
    for params in SEARCH_QUERIES:
        print(f"  search: {params}")
        resp = yt.search().list(
            part="snippet",
            type="video",
            videoDuration="short",
            order="viewCount",
            publishedAfter="2026-05-04T00:00:00Z",  # last 7 days
            relevanceLanguage="en",
            maxResults=50,
            **params,
        ).execute()
        for item in resp.get("items", []):
            cid = item["snippet"]["channelId"]
            vid = item["id"]["videoId"]
            if cid in ALREADY_TRACKED:
                continue
            # Track the first (highest-view per the order=viewCount sort) video per channel.
            if cid not in candidates:
                candidates[cid] = {
                    "top_video_id": vid,
                    "channel_title": item["snippet"]["channelTitle"],
                    "title": item["snippet"]["title"],
                }
    return candidates


def enrich_channel_stats(yt, channel_ids: list[str]) -> dict[str, dict]:
    """Batch channels.list (50 per call) for subs + description."""
    out = {}
    for i in range(0, len(channel_ids), 50):
        batch = channel_ids[i : i + 50]
        resp = yt.channels().list(
            part="snippet,statistics",
            id=",".join(batch),
        ).execute()
        for item in resp.get("items", []):
            stat = item.get("statistics", {})
            snip = item.get("snippet", {})
            try:
                subs = int(stat.get("subscriberCount", 0))
            except ValueError:
                subs = 0
            out[item["id"]] = {
                "channel_id": item["id"],
                "title": snip.get("title", ""),
                "handle": (snip.get("customUrl") or "").lstrip("@") or None,
                "subscriber_count": subs,
                "total_views": int(stat.get("viewCount", 0) or 0),
                "video_count": int(stat.get("videoCount", 0) or 0),
                "description": snip.get("description", ""),
                "default_language": snip.get("defaultLanguage")
                                    or snip.get("country", ""),
            }
    return out


def enrich_video_views(yt, video_ids: list[str]) -> dict[str, int]:
    """Batch videos.list for view counts."""
    out = {}
    for i in range(0, len(video_ids), 50):
        batch = video_ids[i : i + 50]
        resp = yt.videos().list(
            part="statistics",
            id=",".join(batch),
        ).execute()
        for item in resp.get("items", []):
            try:
                out[item["id"]] = int(item.get("statistics", {}).get("viewCount", 0))
            except ValueError:
                out[item["id"]] = 0
    return out


def looks_english(channel: dict) -> bool:
    """Heuristic: defaultLanguage starts with en, OR description is mostly ASCII."""
    lang = (channel.get("default_language") or "").lower()
    if lang.startswith("en"):
        return True
    if lang and not lang.startswith("en"):
        return False  # explicit non-English → reject
    desc = channel.get("description", "")
    if not desc:
        return True  # unknown — allow, manual review will catch
    ascii_chars = sum(1 for c in desc if ord(c) < 128)
    return (ascii_chars / max(len(desc), 1)) > 0.85


def main() -> int:
    yt = build("youtube", "v3", developerKey=API_KEY, cache_discovery=False)

    print("[1/4] collect candidate channels via search.list")
    candidates = collect_candidate_channels(yt)
    print(f"  collected {len(candidates)} unique candidate channels")

    print("[2/4] enrich channel stats")
    channel_stats = enrich_channel_stats(yt, list(candidates.keys()))
    print(f"  got stats for {len(channel_stats)} channels")

    print("[3/4] enrich top-video view counts")
    sample_video_ids = [c["top_video_id"] for c in candidates.values()]
    video_views = enrich_video_views(yt, sample_video_ids)
    print(f"  got views for {len(video_views)} videos")

    print("[4/4] filter + score + rank")
    scored = []
    for cid, sample in candidates.items():
        chan = channel_stats.get(cid)
        if not chan:
            continue
        if chan["subscriber_count"] < MIN_SUBS or chan["subscriber_count"] > MAX_SUBS:
            continue
        if not looks_english(chan):
            continue
        top_views = video_views.get(sample["top_video_id"], 0)
        if top_views < 100_000:
            continue  # need a real viral signal
        # Engagement ratio: how many views on the recent viral short per subscriber.
        # Capped at 1000 to prevent a single video outlier from dominating.
        engagement = min(top_views / max(chan["subscriber_count"], 1), 1000.0)
        scored.append({
            **chan,
            "top_video_id": sample["top_video_id"],
            "top_video_title": sample["title"],
            "top_video_views": top_views,
            "engagement_ratio": engagement,
        })
    scored.sort(key=lambda c: c["engagement_ratio"], reverse=True)
    top = scored[:TARGET_COUNT]
    print(f"  filtered {len(scored)} pass criteria; taking top {len(top)}")

    print("[5/5] write proposal markdown")
    write_proposal(top)
    print(f"  wrote {len(top)} channels to work/proposed/harvest-seed-channels.md")
    return 0


def write_proposal(channels: list[dict]) -> None:
    out_path = (Path(__file__).resolve().parent.parent.parent
                / "harvest-seed-channels.md")
    lines = [
        "# HARVEST seed proposal — 50 channels",
        "",
        "**Date:** 2026-05-10",
        "**Generated by:** `scripts/generate_seed_proposal.py`",
        "**Quota burned:** ~404 units (4 search.list + 2 channels.list batches + 2 videos.list batches)",
        "**Status:** PROPOSAL — Andy reviews; bulk-add via `python -m pollers.seed --from-file work/proposed/harvest-seed-channels.md`",
        "",
        "## Selection criteria",
        "",
        f"- `subscriber_count` between {MIN_SUBS:,} and {MAX_SUBS:,} (growers, not established giants)",
        "- English-leaning: `defaultLanguage` starts with `en`, OR description >85% ASCII",
        "- Has at least one short uploaded in the last 7 days with ≥100K views",
        "- Already-tracked channels excluded (MrBeast, MarkRober, MattRife, dudeperfect, PeterMcKinnon)",
        "- Sorted by engagement ratio (top short's views ÷ subscriber count, capped at 1000×)",
        "",
        "## Sampling method",
        "",
        "Four diverse `search.list` queries, all `videoDuration=short`, `order=viewCount`,",
        "`publishedAfter=7d`, `relevanceLanguage=en`, `regionCode=US`:",
        "",
        "- `q='shorts'` — broad",
        "- `q='viral'` — explicit viral intent",
        "- `q='challenge'` — common shorts genre",
        "- `q='tutorial'` — informational shorts",
        "",
        "Aggregated unique channel_ids, batch-enriched stats, scored.",
        "",
        "## How to bulk-add (after review)",
        "",
        "Strip lines you don't want (use the leading `@handle` column), then:",
        "",
        "```bash",
        "cd ~/.openclaw/workspace/harvest    # (or current path)",
        ".venv/bin/python -m pollers.seed --from-file work/proposed/harvest-seed-channels.md",
        "```",
        "",
        "The `pollers.seed` CLI ignores blank lines and `#` comments, and accepts both",
        "`@handle` and full channel-id formats per line.",
        "",
        "## The 50 candidates",
        "",
        "| # | @handle | Subs | Top short views | Engagement | Title | Top short |",
        "|---|---|---|---|---|---|---|",
    ]
    for i, c in enumerate(channels, 1):
        handle = f"@{c['handle']}" if c.get("handle") else c["channel_id"]
        title = (c["title"] or "")[:40].replace("|", "/")
        top_title = (c["top_video_title"] or "")[:50].replace("|", "/")
        lines.append(
            f"| {i} | {handle} | {c['subscriber_count']:,} | "
            f"{c['top_video_views']:,} | {c['engagement_ratio']:.2f}× | "
            f"{title} | {top_title} |"
        )

    lines += [
        "",
        "## Bulk-add input (cleaned, one handle per line — comment-out rejects with `#`)",
        "",
        "```",
    ]
    for c in channels:
        h = f"@{c['handle']}" if c.get("handle") else c["channel_id"]
        lines.append(h)
    lines += ["```", ""]
    out_path.write_text("\n".join(lines))


if __name__ == "__main__":
    sys.exit(main())

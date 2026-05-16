"""HARVEST cron-driven poller.

For each active channel:
  1. scrapetube discovers up to 10 recent videos (shorts by default).
     Falls back to yt-dlp --flat-playlist if scrapetube returns empty.
  2. YouTube Data API v3 batch-enriches the video stats (view_count,
     like_count, duration_sec, published_at). Falls back to yt-dlp
     per-video metadata if Data API quota is exhausted.
  3. New videos (not in `videos` table) get an embed of their title
     and a fresh row in `videos`. Existing videos get a snapshot only.
  4. Every video — new and existing — gets a fresh `video_snapshots` row.
  5. Channel-level stats get a fresh `channel_snapshots` row.
  6. `channels.last_polled_at` is bumped.

Logs to logs/poll-YYYY-MM-DD.log (file) AND stdout (cron captures).
"""

from __future__ import annotations

import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Iterable

from db.connection import conn
from db import queries
from embeddings import embed_sync
from fetchers import scrapetube_client, youtube_data_api, yt_dlp_fallback
from fetchers.youtube_data_api import QuotaExceededError

log = logging.getLogger("harvest.poll")

INTER_CHANNEL_SLEEP = 1.0  # seconds — scrapetube rate-limit hygiene
VIDEOS_PER_CHANNEL = 10


def setup_logging() -> None:
    """Wire up file + stdout handlers. Called by the CLI entry point."""
    log_dir = Path(os.environ.get(
        "HARVEST_LOG_DIR",
        Path(__file__).resolve().parent.parent / "logs",
    ))
    log_dir.mkdir(parents=True, exist_ok=True)
    today = datetime.utcnow().strftime("%Y-%m-%d")
    fh = logging.FileHandler(log_dir / f"poll-{today}.log")
    sh = logging.StreamHandler(sys.stdout)
    fmt = logging.Formatter("%(asctime)s [%(name)s] %(levelname)s: %(message)s")
    fh.setFormatter(fmt)
    sh.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    # Avoid duplicate handlers on re-entry.
    root.handlers = [fh, sh]


def poll_one_channel(c, channel: dict, *, data_api_disabled: bool = False) -> dict:
    """Process a single channel. Returns a per-channel summary dict.
    Caller is responsible for c.commit() and inter-channel sleep."""
    cid = channel["channel_id"]
    log.info("polling %s (%s)", cid, channel.get("title") or "?")
    summary = {"channel_id": cid, "videos_seen": 0, "new_videos": 0,
               "embeddings": 0, "data_api_used": not data_api_disabled,
               "fell_back_to_yt_dlp": False, "errors": []}

    # 1. Discovery
    videos = []
    try:
        videos = scrapetube_client.get_channel_videos(cid, limit=VIDEOS_PER_CHANNEL)
    except Exception as e:
        log.warning("  scrapetube failed: %s", e)
    if not videos:
        log.info("  scrapetube returned 0 — falling back to yt-dlp")
        summary["fell_back_to_yt_dlp"] = True
        videos = yt_dlp_fallback.get_channel_videos(cid, limit=VIDEOS_PER_CHANNEL)
    summary["videos_seen"] = len(videos)
    if not videos:
        log.warning("  no videos found from any source — skipping channel")
        return summary

    # 2. Batch-enrich stats via Data API (skip if quota was already exhausted this poll)
    stats: dict[str, dict] = {}
    if not data_api_disabled:
        try:
            stats = youtube_data_api.get_videos_batch([v["video_id"] for v in videos])
        except QuotaExceededError as e:
            log.warning("  Data API quota exhausted: %s — disabling for rest of poll", e)
            summary["errors"].append("data_api_quota_exceeded")
            summary["data_api_used"] = False
            data_api_disabled = True
        except Exception as e:
            log.warning("  Data API call failed: %s", e)
            summary["errors"].append(f"data_api: {e}")

    # 3. New vs existing
    existing = queries.get_existing_video_ids(c, cid)
    new_ids = [v["video_id"] for v in videos if v["video_id"] not in existing]
    summary["new_videos"] = len(new_ids)
    log.info("  videos: %d total, %d new", len(videos), len(new_ids))

    # 4. Embed + insert each new video
    for v in videos:
        if v["video_id"] not in new_ids:
            continue
        s = stats.get(v["video_id"], {})
        title = (s.get("title") or v["title"] or "").strip()
        title_emb = None
        if title:
            try:
                title_emb = embed_sync(title)
                summary["embeddings"] += 1
            except Exception as e:
                log.warning("  embed failed for %s: %s", v["video_id"], e)
                summary["errors"].append(f"embed:{v['video_id']}")
        queries.insert_video(
            c,
            video_id=v["video_id"],
            channel_id=cid,
            title=title,
            title_embedding=title_emb,
            published_at=s.get("published_at"),
            duration_sec=s.get("duration_sec"),
            is_short=s.get("is_short"),
            thumbnail_url=v.get("thumbnail_url"),
        )

    # 5. Snapshot every video (new + existing) — but only if Data API gave us numbers
    if stats:
        snap_rows = []
        for v in videos:
            s = stats.get(v["video_id"])
            if not s:
                continue
            snap_rows.append((v["video_id"], s.get("view_count"),
                              s.get("like_count"), s.get("comment_count")))
        n_snaps = queries.insert_video_snapshots_batch(c, snap_rows)
        log.info("  inserted %d video_snapshots", n_snaps)

    # 6. Channel snapshot
    if not data_api_disabled:
        try:
            chan_meta = youtube_data_api.get_channel_metadata(cid)
            queries.insert_channel_snapshot(
                c,
                channel_id=cid,
                subscriber_count=chan_meta["subscriber_count"],
                total_views=chan_meta["total_views"],
                video_count=chan_meta["video_count"],
            )
        except Exception as e:
            log.warning("  channel_snapshot failed: %s", e)
            summary["errors"].append(f"channel_snapshot: {e}")

    queries.update_channel_last_polled(c, cid)
    return summary


def poll_all_channels() -> dict:
    """Iterate all is_active channels and poll each. Returns aggregate summary."""
    t0 = time.time()
    log.info("HARVEST poll starting")
    agg = {"started_at": datetime.utcnow().isoformat() + "Z",
           "channels_polled": 0, "channels_failed": 0,
           "videos_seen": 0, "new_videos": 0, "embeddings": 0,
           "per_channel": []}
    data_api_disabled = False
    with conn() as c:
        channels = queries.get_active_channels(c)
        log.info("found %d active channels", len(channels))
        for channel in channels:
            try:
                s = poll_one_channel(c, channel, data_api_disabled=data_api_disabled)
                if not s["data_api_used"]:
                    data_api_disabled = True
                agg["channels_polled"] += 1
                agg["videos_seen"] += s["videos_seen"]
                agg["new_videos"] += s["new_videos"]
                agg["embeddings"] += s["embeddings"]
                agg["per_channel"].append(s)
                c.commit()
            except Exception as e:
                log.exception("channel %s crashed: %s", channel.get("channel_id"), e)
                agg["channels_failed"] += 1
                c.rollback()
            time.sleep(INTER_CHANNEL_SLEEP)
    agg["duration_sec"] = round(time.time() - t0, 1)
    log.info("HARVEST poll done in %.1fs: %d polled, %d failed, %d new videos, %d embeddings",
             agg["duration_sec"], agg["channels_polled"], agg["channels_failed"],
             agg["new_videos"], agg["embeddings"])
    return agg


def _cli() -> int:
    setup_logging()
    summary = poll_all_channels()
    return 0 if summary["channels_failed"] == 0 else 2


if __name__ == "__main__":
    sys.exit(_cli())

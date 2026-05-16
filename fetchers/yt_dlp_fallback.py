"""yt-dlp fallback when scrapetube's HTML parsing breaks (which YouTube
periodically does — see recon brief). Uses --flat-playlist for fast
channel listing and --dump-single-json for single-video metadata.

Costs: 0 quota, but slower than scrapetube (~1s per channel listing,
~1s per single-video metadata fetch). Acceptable as a fallback.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from typing import Any

log = logging.getLogger(__name__)


class YtDlpNotInstalled(RuntimeError):
    pass


def _yt_dlp_path() -> str:
    p = shutil.which("yt-dlp")
    if not p:
        raise YtDlpNotInstalled(
            "yt-dlp not on PATH. Install with: pip install yt-dlp"
        )
    return p


def get_channel_videos(channel_id: str, *, limit: int = 10) -> list[dict]:
    """Return [{video_id, title, thumbnail_url}] from a channel's shorts tab.
    Uses --flat-playlist for speed (skips per-video page fetches)."""
    yt = _yt_dlp_path()
    url = f"https://www.youtube.com/channel/{channel_id}/shorts"
    cmd = [
        yt, "--skip-download", "--flat-playlist", "--dump-single-json",
        "--playlist-end", str(limit), url,
    ]
    try:
        out = subprocess.run(
            cmd, capture_output=True, text=True, timeout=60, check=True,
        )
    except subprocess.CalledProcessError as e:
        log.warning("yt-dlp listing failed for %s: %s", channel_id, e.stderr[:300])
        return []
    except subprocess.TimeoutExpired:
        log.warning("yt-dlp listing timeout for %s", channel_id)
        return []
    try:
        data = json.loads(out.stdout)
    except json.JSONDecodeError:
        return []
    videos = []
    for entry in data.get("entries", [])[:limit]:
        vid = entry.get("id")
        if not vid:
            continue
        videos.append({
            "video_id": vid,
            "title": entry.get("title") or "",
            "thumbnail_url": (entry.get("thumbnails") or [{}])[-1].get("url"),
            "raw": entry,
        })
    return videos


def get_video_metadata(video_id: str) -> dict | None:
    """Single-video metadata fallback when Data API is exhausted."""
    yt = _yt_dlp_path()
    url = f"https://www.youtube.com/watch?v={video_id}"
    cmd = [yt, "--skip-download", "--dump-single-json", url]
    try:
        out = subprocess.run(
            cmd, capture_output=True, text=True, timeout=30, check=True,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        log.warning("yt-dlp metadata failed for %s: %s", video_id, e)
        return None
    try:
        d = json.loads(out.stdout)
    except json.JSONDecodeError:
        return None
    return {
        "video_id": d.get("id", video_id),
        "title": d.get("title", ""),
        "view_count": d.get("view_count"),
        "like_count": d.get("like_count"),
        "comment_count": d.get("comment_count"),
        "duration_sec": d.get("duration"),
        "is_short": (d.get("duration") or 9999) <= 180,
        "thumbnail_url": d.get("thumbnail"),
    }

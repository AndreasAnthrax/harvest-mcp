"""YouTube Data API v3 wrapper. Two operations:

  1. get_channel_metadata(handle_or_id) -> resolves to channel_id and pulls
     title, description, subscriber_count, etc. (1 quota unit per call)

  2. get_videos_batch([video_ids]) -> {video_id: {view_count, like_count,
     duration_sec, is_short, published_at, ...}}.  Up to 50 ids per call,
     1 quota unit per call.

Free tier is 10K units/day. HARVEST burns ~5 units per poll cycle for 50
channels (1 channel-meta call + 5 video batches), so ~20 polls/day = 100
units. ~1% of the free quota.

Raises QuotaExceededError when Data API returns 403 quotaExceeded — caller
should fall back to scrapetube's lossy strings or skip enrichment for the
remainder of the cycle.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import Iterable

# .env loaded by db/connection.py; safe to read os.environ here.
YT_API_KEY = os.environ.get("YOUTUBE_API_KEY")


class QuotaExceededError(RuntimeError):
    """YouTube Data API daily quota exhausted."""


def _client():
    if not YT_API_KEY:
        raise RuntimeError(
            "YOUTUBE_API_KEY not set. See .env.example for setup steps."
        )
    # Lazy import — not a hard dep for tests that mock this module.
    from googleapiclient.discovery import build
    return build("youtube", "v3", developerKey=YT_API_KEY, cache_discovery=False)


def _wrap_quota(call):
    """Run a Data API call; convert 403 quotaExceeded to QuotaExceededError."""
    from googleapiclient.errors import HttpError
    try:
        return call.execute()
    except HttpError as e:
        if e.resp.status == 403 and b"quotaExceeded" in (e.content or b""):
            raise QuotaExceededError(str(e)) from e
        raise


def get_channel_metadata(channel_input: str) -> dict:
    """Resolve a channel by id (UC...) or @handle. Returns the parsed dict."""
    yt = _client()
    if _looks_like_channel_id(channel_input):
        call = yt.channels().list(part="snippet,statistics", id=channel_input)
    else:
        handle = channel_input.lstrip("@").split("/")[-1]
        call = yt.channels().list(part="snippet,statistics", forHandle=handle)
    resp = _wrap_quota(call)
    items = resp.get("items") or []
    if not items:
        raise ValueError(f"Channel not found: {channel_input!r}")
    return _parse_channel(items[0])


def get_videos_batch(video_ids: list[str]) -> dict[str, dict]:
    """Batch enrich up to len(video_ids) videos. Splits into chunks of 50.
    Returns {video_id: parsed_dict}. Missing ids (deleted videos) are absent."""
    yt = _client()
    out: dict[str, dict] = {}
    for chunk in _chunks(video_ids, 50):
        call = yt.videos().list(
            part="statistics,contentDetails,snippet",
            id=",".join(chunk),
        )
        resp = _wrap_quota(call)
        for item in resp.get("items", []):
            out[item["id"]] = _parse_video(item)
    return out


def get_top_comments(video_id: str, max_results: int = 20) -> list[dict]:
    """Fetch top-level comments for a video, sorted by relevance.

    Single-page fetch — YouTube caps maxResults at 100 per page; if a future
    caller ever needs >100, add pagination via pageToken. 1 quota unit per call.

    Returns list of {author, text, like_count, published_at} dicts.
    """
    if max_results > 100:
        max_results = 100
    yt = _client()
    call = yt.commentThreads().list(
        part="snippet",
        videoId=video_id,
        order="relevance",
        maxResults=int(max_results),
        textFormat="plainText",
    )
    resp = _wrap_quota(call)
    out = []
    for item in resp.get("items", []):
        top = ((item.get("snippet") or {}).get("topLevelComment") or {}).get("snippet") or {}
        out.append({
            "author": top.get("authorDisplayName", ""),
            "text": top.get("textDisplay", ""),
            "like_count": _to_int(top.get("likeCount")) or 0,
            "published_at": _parse_iso8601_datetime(top.get("publishedAt")),
        })
    return out


# ---------------------------------------------------------------------------
# URL → video_id
# ---------------------------------------------------------------------------

_VID_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_URL_PATTERNS = (
    re.compile(r"youtube\.com/watch\?(?:[^#]*&)?v=([A-Za-z0-9_-]{11})"),
    re.compile(r"youtu\.be/([A-Za-z0-9_-]{11})"),
    re.compile(r"youtube\.com/shorts/([A-Za-z0-9_-]{11})"),
    re.compile(r"youtube\.com/embed/([A-Za-z0-9_-]{11})"),
    re.compile(r"youtube\.com/live/([A-Za-z0-9_-]{11})"),
)


def extract_video_id(url_or_id: str) -> str:
    """Accept a full YouTube URL or bare 11-char video_id; return the video_id."""
    s = (url_or_id or "").strip()
    if not s:
        raise ValueError("video_id_or_url must not be empty")
    if _VID_ID_RE.match(s):
        return s
    for pat in _URL_PATTERNS:
        m = pat.search(s)
        if m:
            return m.group(1)
    raise ValueError(f"Could not extract video_id from: {url_or_id!r}")


# ---------------------------------------------------------------------------
# parsers
# ---------------------------------------------------------------------------

_UC_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")


def _looks_like_channel_id(s: str) -> bool:
    return bool(_UC_RE.match(s))


def _parse_channel(item: dict) -> dict:
    snip = item.get("snippet") or {}
    stat = item.get("statistics") or {}
    return {
        "channel_id": item["id"],
        "handle": (snip.get("customUrl") or "").lstrip("@") or None,
        "title": snip.get("title", ""),
        "description": snip.get("description", ""),
        "subscriber_count": _to_int(stat.get("subscriberCount")),
        "total_views": _to_int(stat.get("viewCount")),
        "video_count": _to_int(stat.get("videoCount")),
    }


def _parse_video(item: dict) -> dict:
    snip = item.get("snippet") or {}
    stat = item.get("statistics") or {}
    cont = item.get("contentDetails") or {}
    duration_sec = _parse_iso8601_duration(cont.get("duration"))
    return {
        "video_id": item["id"],
        "title": snip.get("title", ""),
        "published_at": _parse_iso8601_datetime(snip.get("publishedAt")),
        "duration_sec": duration_sec,
        # Shorts: ≤60s for legacy, ≤180s for new shorts. Use 60s as the conservative cutoff.
        "is_short": (duration_sec is not None and duration_sec <= 180),
        "view_count": _to_int(stat.get("viewCount")),
        "like_count": _to_int(stat.get("likeCount")),
        "comment_count": _to_int(stat.get("commentCount")),
    }


_ISO_DUR_RE = re.compile(
    r"^P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$"
)


def _parse_iso8601_duration(s: str | None) -> int | None:
    """Parse YouTube's PT##H##M##S into seconds. Returns None if unparseable."""
    if not s:
        return None
    m = _ISO_DUR_RE.match(s)
    if not m:
        return None
    days, hours, minutes, seconds = (int(g) if g else 0 for g in m.groups())
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def _parse_iso8601_datetime(s: str | None) -> datetime | None:
    if not s:
        return None
    # YouTube returns 'YYYY-MM-DDTHH:MM:SSZ'
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def _to_int(v) -> int | None:
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i : i + n]

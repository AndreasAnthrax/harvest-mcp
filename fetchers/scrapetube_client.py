"""scrapetube wrapper. Discovery only — view counts and timestamps from
this source are UI strings, NOT clean numbers (per recon brief). Use
youtube_data_api.get_videos_batch for the actual stats.
"""

from __future__ import annotations

from typing import Any

import scrapetube


def get_channel_videos(
    channel_id: str,
    *,
    limit: int = 10,
    content_type: str = "shorts",
    sleep: float = 1.0,
) -> list[dict]:
    """Return [{video_id, title, thumbnail_url, raw}] for the channel.

    content_type defaults to "shorts" — HARVEST's primary use case is
    surfacing short-form viral candidates for SupoClip. Pass "videos"
    for long-form, "streams" for live/VOD.
    """
    out: list[dict] = []
    for v in scrapetube.get_channel(
        channel_id=channel_id, limit=limit, content_type=content_type, sleep=sleep,
    ):
        out.append({
            "video_id": v["videoId"],
            "title": _extract_title(v),
            "thumbnail_url": _extract_thumbnail(v),
            "raw": v,
        })
    return out


def _extract_title(v: dict) -> str:
    """YouTube renderer titles arrive in two shapes for videoRenderer:
    {"runs": [{"text": "..."}]} or {"simpleText": "..."}.
    Shorts use the reelWatchEndpoint shape where the title lives under
    'accessibility' / 'overlayMetadata' instead — those return empty here.
    Production code falls back to Data API's snippet.title, which is always
    populated, so a missed extraction here is a soft loss."""
    title = v.get("title") or v.get("headline") or v.get("accessibility") or {}
    if isinstance(title, str):
        return title
    if isinstance(title, dict):
        runs = title.get("runs")
        if runs:
            return "".join(r.get("text", "") for r in runs if isinstance(r, dict))
        if title.get("simpleText"):
            return title["simpleText"]
        # reelWatchEndpoint accessibility shape: {"accessibilityData": {"label": "..."}}
        ad = title.get("accessibilityData") or {}
        if ad.get("label"):
            return ad["label"]
    return ""


def _extract_thumbnail(v: dict) -> str | None:
    """Pick the highest-resolution thumbnail URL available."""
    thumb = v.get("thumbnail") or {}
    thumbs = thumb.get("thumbnails") or []
    if not thumbs:
        return None
    # YouTube returns thumbnails sorted ascending by size; take the largest.
    return thumbs[-1].get("url")

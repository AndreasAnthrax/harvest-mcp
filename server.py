"""HARVEST FastMCP server. Exposes the 7 tools defined in tools.py.

Run:
    cd ~/.openclaw/workspace/harvest    # (or wherever HARVEST is installed)
    .venv/bin/python server.py            # stdio transport (for MCP hosts)

CLIPPER and any other MCP host adds this server to its config:
    {
      "mcpServers": {
        "harvest": {
          "command": "/Users/andydominguez/.openclaw/workspace/harvest/.venv/bin/python",
          "args": ["/Users/andydominguez/.openclaw/workspace/harvest/server.py"],
          "env": {}
        }
      }
    }
"""

from __future__ import annotations

import logging
import sys
from typing import Any

from fastmcp import FastMCP

from db.connection import conn
import tools

logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
log = logging.getLogger("harvest.server")

mcp = FastMCP("harvest")


# ---------------------------------------------------------------------------
# Read tools — open a fresh connection per call, no commit needed
# ---------------------------------------------------------------------------

@mcp.tool()
def harvest_trends(
    niche: str | None = None,
    content_type: str = "shorts",
    metric: str = "views_24h",
    limit: int = 50,
) -> list[dict]:
    """Sort tracked channels by velocity. metric ∈ {views_24h, views_48h, subs_24h, subs_48h}.
    Optional niche filter via embedding similarity on channel descriptions."""
    with conn() as c:
        return tools.harvest_trends(
            c, niche=niche, content_type=content_type, metric=metric, limit=limit,
        )


@mcp.tool()
def harvest_recent_uploads(
    within_hours: int = 24,
    min_views: int = 10000,
    channel_ids: list[str] | None = None,
) -> list[dict]:
    """New videos from tracked channels above a view floor. Returns
    video_id, title, channel, current views, views/hour, URL."""
    with conn() as c:
        return tools.harvest_recent_uploads(
            c, within_hours=within_hours, min_views=min_views, channel_ids=channel_ids,
        )


@mcp.tool()
def harvest_similar_channels(seed_channel_id: str, limit: int = 20) -> list[dict]:
    """pgvector cosine similarity on description_embedding.
    Returns channels ordered by similarity (highest first)."""
    with conn() as c:
        return tools.harvest_similar_channels(c, seed_channel_id=seed_channel_id, limit=limit)


@mcp.tool()
def harvest_channel_detail(channel_id: str) -> dict:
    """Full channel snapshot with growth trajectory over last 7/30 days,
    recent videos, and clip-performance score (if any)."""
    with conn() as c:
        return tools.harvest_channel_detail(c, channel_id=channel_id)


@mcp.tool()
def harvest_top_comments_for_video(
    video_id_or_url: str,
    max_results: int = 20,
) -> dict:
    """Top N YouTube comments (top-level only) for a video, sorted by relevance.

    Accepts a full URL (youtube.com/watch?v=X, youtu.be/X, /shorts/X, /embed/X,
    /live/X) or a bare 11-char video_id. Default max_results=20; YouTube caps
    a single page at 100. No DB access — pure YouTube Data API v3 call.

    Returns {video_id, fetched_at, comments: [{author, text, like_count,
    published_at}]}, or {"error": <code>, ...} on quota / missing / disabled.
    """
    return tools.harvest_top_comments_for_video(
        video_id_or_url=video_id_or_url,
        max_results=max_results,
    )


# ---------------------------------------------------------------------------
# Write tools — open a fresh connection, commit inside the tool function
# ---------------------------------------------------------------------------

@mcp.tool()
def harvest_add_channel(channel_url_or_handle: str) -> dict:
    """Add a channel to the watchlist. Resolves @handle or URL → channel_id,
    fetches metadata, generates description embedding. Idempotent — re-running
    on a tracked channel refreshes metadata in place."""
    with conn() as c:
        return tools.harvest_add_channel(c, channel_url_or_handle)


@mcp.tool()
def harvest_log_clip_performance(
    video_id: str,
    supoclip_task_id: str,
    render_status: str,
    clip_count: int,
) -> dict:
    """CLIPPER's feedback loop. Logs a render attempt and refreshes
    channel_score. render_status ∈ {success, failed, completed_no_clips}."""
    with conn() as c:
        return tools.harvest_log_clip_performance(
            c,
            video_id=video_id,
            supoclip_task_id=supoclip_task_id,
            render_status=render_status,
            clip_count=clip_count,
        )


if __name__ == "__main__":
    log.info("HARVEST MCP server starting (stdio transport)")
    mcp.run()

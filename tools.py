"""HARVEST tool implementations. Each function takes a psycopg connection
and the tool's args, returns a JSON-serializable result.

server.py wraps each one in a FastMCP @mcp.tool() decorator and supplies
the connection via `with conn() as c:`. Splitting the wrapper from the
SQL keeps tools.py testable without FastMCP and lets future siblings
(CLIPPER's own MCP, etc.) call the same functions directly.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from db import queries
from embeddings import embed_sync
from fetchers.youtube_data_api import (
    QuotaExceededError,
    extract_video_id,
    get_top_comments,
)
from pollers.seed import add_channel as _seed_add_channel


# ---------------------------------------------------------------------------
# 1. harvest_trends
# ---------------------------------------------------------------------------

ALLOWED_METRICS = {"views_24h", "views_48h", "subs_24h", "subs_48h"}


def harvest_trends(
    conn,
    *,
    niche: str | None = None,
    content_type: str = "shorts",
    metric: str = "views_24h",
    limit: int = 50,
) -> list[dict]:
    """Sort tracked channels by velocity. metric ∈ {views_24h, views_48h, subs_24h, subs_48h}.

    Niche filter (optional): embed the niche string via PolyLLM, return only
    channels whose description_embedding is within cosine_distance < 0.5 of it,
    ordered by similarity within the velocity ranking.

    content_type is currently a placeholder for future filtering — channels
    don't carry a content-type tag yet, so we accept the parameter and ignore.
    """
    if metric not in ALLOWED_METRICS:
        raise ValueError(f"metric must be one of {sorted(ALLOWED_METRICS)}; got {metric!r}")

    interval = "24 hours" if metric.endswith("_24h") else "48 hours"
    is_views = metric.startswith("views_")

    niche_emb = embed_sync(niche.strip()) if niche and niche.strip() else None

    sql = f"""
        WITH latest AS (
            SELECT DISTINCT ON (channel_id)
                channel_id, total_views, subscriber_count
            FROM channel_snapshots
            ORDER BY channel_id, snapshot_at DESC
        ),
        baseline AS (
            SELECT DISTINCT ON (channel_id)
                channel_id, total_views, subscriber_count
            FROM channel_snapshots
            WHERE snapshot_at <= NOW() - INTERVAL '{interval}'
            ORDER BY channel_id, snapshot_at DESC
        )
        SELECT
            c.channel_id,
            c.handle,
            c.title,
            c.subscriber_count,
            c.last_polled_at,
            (l.total_views      - COALESCE(b.total_views,      l.total_views)) AS views_delta,
            (l.subscriber_count - COALESCE(b.subscriber_count, l.subscriber_count)) AS subs_delta
            {", 1 - (c.description_embedding <=> %(niche_emb)s::vector) AS niche_similarity" if niche_emb else ""}
        FROM channels c
        JOIN latest   l USING (channel_id)
        LEFT JOIN baseline b USING (channel_id)
        WHERE c.is_active = TRUE
        {"AND c.description_embedding IS NOT NULL AND (1 - (c.description_embedding <=> %(niche_emb)s::vector)) > 0.5" if niche_emb else ""}
        ORDER BY {"views_delta" if is_views else "subs_delta"} DESC
        LIMIT %(limit)s
    """
    params = {"limit": limit}
    if niche_emb is not None:
        params["niche_emb"] = niche_emb

    with conn.cursor() as cur:
        cur.execute(sql, params)
        rows = list(cur.fetchall())
    return [_serialize_row(r) for r in rows]


# ---------------------------------------------------------------------------
# 2. harvest_recent_uploads
# ---------------------------------------------------------------------------

def harvest_recent_uploads(
    conn,
    *,
    within_hours: int = 24,
    min_views: int = 10000,
    channel_ids: list[str] | None = None,
) -> list[dict]:
    """New videos from tracked channels above a view floor."""
    sql = """
        WITH latest_snap AS (
            SELECT DISTINCT ON (video_id)
                video_id, view_count, snapshot_at
            FROM video_snapshots
            ORDER BY video_id, snapshot_at DESC
        )
        SELECT
            v.video_id,
            v.title,
            v.channel_id,
            c.title  AS channel_title,
            c.handle AS channel_handle,
            v.published_at,
            v.duration_sec,
            v.is_short,
            v.thumbnail_url,
            ls.view_count,
            CASE
                WHEN v.published_at IS NULL THEN NULL
                ELSE ls.view_count::float / GREATEST(
                    EXTRACT(EPOCH FROM (NOW() - v.published_at)) / 3600.0, 1.0
                )
            END AS views_per_hour,
            'https://www.youtube.com/watch?v=' || v.video_id AS url
        FROM videos v
        JOIN channels c USING (channel_id)
        LEFT JOIN latest_snap ls ON ls.video_id = v.video_id
        WHERE v.published_at >= NOW() - make_interval(hours => %(within)s)
          AND COALESCE(ls.view_count, 0) >= %(min_views)s
          AND (%(channel_ids)s::text[] IS NULL OR v.channel_id = ANY(%(channel_ids)s))
        ORDER BY ls.view_count DESC NULLS LAST
        LIMIT 100
    """
    with conn.cursor() as cur:
        cur.execute(sql, {
            "within": int(within_hours),
            "min_views": int(min_views),
            "channel_ids": list(channel_ids) if channel_ids else None,
        })
        rows = list(cur.fetchall())
    return [_serialize_row(r) for r in rows]


# ---------------------------------------------------------------------------
# 3. harvest_similar_channels
# ---------------------------------------------------------------------------

def harvest_similar_channels(
    conn,
    *,
    seed_channel_id: str,
    limit: int = 20,
) -> list[dict]:
    """pgvector cosine similarity on channels.description_embedding."""
    sql = """
        WITH seed AS (
            SELECT description_embedding
            FROM channels
            WHERE channel_id = %(seed_id)s
        )
        SELECT
            c.channel_id,
            c.handle,
            c.title,
            c.subscriber_count,
            c.description,
            1.0 - (c.description_embedding <=> seed.description_embedding) AS cosine_similarity
        FROM channels c
        CROSS JOIN seed
        WHERE c.channel_id != %(seed_id)s
          AND c.description_embedding IS NOT NULL
          AND seed.description_embedding IS NOT NULL
        ORDER BY c.description_embedding <=> seed.description_embedding ASC
        LIMIT %(limit)s
    """
    with conn.cursor() as cur:
        cur.execute(sql, {"seed_id": seed_channel_id, "limit": int(limit)})
        rows = list(cur.fetchall())
    return [_serialize_row(r) for r in rows]


# ---------------------------------------------------------------------------
# 4. harvest_add_channel
# ---------------------------------------------------------------------------

def harvest_add_channel(conn, channel_url_or_handle: str) -> dict:
    """Resolve handle/URL → channel_id, fetch metadata, embed description, insert.
    Idempotent — second call refreshes metadata in place."""
    # Strip trailing slashes and the youtube.com prefix if present
    cleaned = (channel_url_or_handle or "").strip()
    for prefix in ("https://www.youtube.com/", "https://youtube.com/"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix):]
            break
    cleaned = cleaned.rstrip("/")

    cid, inserted = _seed_add_channel(conn, cleaned)
    return {
        "channel_id": cid,
        "input": channel_url_or_handle,
        "inserted": inserted,
        "action": "added" if inserted else "refreshed",
    }


# ---------------------------------------------------------------------------
# 5. harvest_channel_detail
# ---------------------------------------------------------------------------

def harvest_channel_detail(conn, channel_id: str) -> dict:
    """Channel snapshot + 7/30 day growth trajectory + recent videos."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT channel_id, handle, title, subscriber_count, description,
                   added_at, last_polled_at, is_active
            FROM channels WHERE channel_id = %s
        """, (channel_id,))
        chan = cur.fetchone()
        if not chan:
            return {"error": "channel_not_found", "channel_id": channel_id}

        # Trajectory: latest, 7-day-ago, 30-day-ago snapshots
        cur.execute("""
            SELECT
              (SELECT row_to_json(t) FROM (
                  SELECT subscriber_count, total_views, video_count, snapshot_at
                  FROM channel_snapshots WHERE channel_id = %(cid)s
                  ORDER BY snapshot_at DESC LIMIT 1
              ) t) AS now,
              (SELECT row_to_json(t) FROM (
                  SELECT subscriber_count, total_views, video_count, snapshot_at
                  FROM channel_snapshots
                  WHERE channel_id = %(cid)s
                    AND snapshot_at <= NOW() - INTERVAL '7 days'
                  ORDER BY snapshot_at DESC LIMIT 1
              ) t) AS d7,
              (SELECT row_to_json(t) FROM (
                  SELECT subscriber_count, total_views, video_count, snapshot_at
                  FROM channel_snapshots
                  WHERE channel_id = %(cid)s
                    AND snapshot_at <= NOW() - INTERVAL '30 days'
                  ORDER BY snapshot_at DESC LIMIT 1
              ) t) AS d30
        """, {"cid": channel_id})
        traj = cur.fetchone() or {}

        # 10 most recent videos with their latest stats
        cur.execute("""
            WITH latest_snap AS (
                SELECT DISTINCT ON (video_id) video_id, view_count, snapshot_at
                FROM video_snapshots
                ORDER BY video_id, snapshot_at DESC
            )
            SELECT v.video_id, v.title, v.published_at, v.duration_sec,
                   v.is_short, ls.view_count
            FROM videos v
            LEFT JOIN latest_snap ls ON ls.video_id = v.video_id
            WHERE v.channel_id = %s
            ORDER BY v.published_at DESC NULLS LAST
            LIMIT 10
        """, (channel_id,))
        recent_videos = [_serialize_row(r) for r in cur.fetchall()]

        # Clip performance summary (from channel_score materialized view if available)
        cur.execute(
            "SELECT * FROM channel_score WHERE channel_id = %s",
            (channel_id,),
        )
        score = cur.fetchone()

    return {
        "channel": _serialize_row(dict(chan)),
        "trajectory": {
            "now": traj.get("now"),
            "7d_ago": traj.get("d7"),
            "30d_ago": traj.get("d30"),
        },
        "recent_videos": recent_videos,
        "clip_score": _serialize_row(dict(score)) if score else None,
    }


# ---------------------------------------------------------------------------
# 6. harvest_log_clip_performance
# ---------------------------------------------------------------------------

ALLOWED_RENDER_STATUSES = {"success", "failed", "completed_no_clips"}


def harvest_log_clip_performance(
    conn,
    *,
    video_id: str,
    supoclip_task_id: str,
    render_status: str,
    clip_count: int,
) -> dict:
    """CLIPPER's feedback hook. Inserts clip_performance + REFRESHES channel_score.

    `clip_performance.video_id` is intentionally NOT FK-constrained to
    `videos.video_id` (see migrations/2026-05-12-drop-clip-performance-video-fk.sql).
    SupoClip processes arbitrary user-pasted YouTube URLs, including videos
    HARVEST hasn't scraped — those still produce telemetry rows. The
    channel_score MV's INNER JOIN through videos naturally filters
    non-corpus rows out of the aggregate, so they don't skew scoring.
    """
    if render_status not in ALLOWED_RENDER_STATUSES:
        raise ValueError(
            f"render_status must be one of {sorted(ALLOWED_RENDER_STATUSES)}; "
            f"got {render_status!r}"
        )
    queries.insert_clip_performance(
        conn,
        video_id=video_id,
        supoclip_task_id=supoclip_task_id,
        render_status=render_status,
        clip_count=int(clip_count),
    )
    conn.commit()
    # CONCURRENTLY requires being outside a transaction.
    # psycopg's autocommit=False means we just committed above; the REFRESH
    # below runs in its own implicit transaction.
    queries.refresh_channel_score(conn)
    conn.commit()
    return {
        "ok": True,
        "video_id": video_id,
        "supoclip_task_id": supoclip_task_id,
        "render_status": render_status,
        "clip_count": clip_count,
    }


# ---------------------------------------------------------------------------
# 7. harvest_top_comments_for_video
# ---------------------------------------------------------------------------

def harvest_top_comments_for_video(
    video_id_or_url: str,
    *,
    max_results: int = 20,
) -> dict:
    """Fetch top-level YouTube comments for a video, sorted by relevance.

    Top-level comments only — replies are excluded for quota economy and
    higher signal-to-noise (Stage B treats top-level high-like comments as
    crowd-validated hooks; reply threads are mostly conversation noise).

    Single-page fetch. YouTube's commentThreads.list caps maxResults at 100
    per page; if a future caller ever passes max_results > 100 the fetcher
    silently clamps to 100. Add pagination here if that ceiling is ever a
    real constraint.

    Returns:
        {
            "video_id": "<11-char id>",
            "fetched_at": "<ISO 8601 UTC>",
            "comments": [
                {"author", "text", "like_count", "published_at"},
                ...
            ],
        }

    On error returns {"error": <code>, ...}. Error codes:
        invalid_input        — URL didn't parse / empty string
        quota_exceeded       — YouTube Data API daily quota hit
        video_not_found      — video_id doesn't exist
        comments_disabled    — uploader disabled comments
    """
    try:
        video_id = extract_video_id(video_id_or_url)
    except ValueError as e:
        return {"error": "invalid_input", "detail": str(e)}

    try:
        raw = get_top_comments(video_id, max_results=int(max_results))
    except QuotaExceededError as e:
        return {"error": "quota_exceeded", "video_id": video_id, "detail": str(e)}
    except Exception as e:
        msg = str(e)
        if "commentsDisabled" in msg:
            return {"error": "comments_disabled", "video_id": video_id}
        if "videoNotFound" in msg or "404" in msg:
            return {"error": "video_not_found", "video_id": video_id}
        raise

    return {
        "video_id": video_id,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "comments": [_serialize_row(c) for c in raw],
    }


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _serialize_row(row: Any) -> Any:
    """Convert datetimes to ISO strings, vectors to lists, for JSON safety."""
    if row is None:
        return None
    if isinstance(row, dict):
        out = {}
        for k, v in row.items():
            if isinstance(v, datetime):
                out[k] = v.isoformat()
            elif hasattr(v, "tolist"):  # numpy / pgvector
                out[k] = v.tolist()
            else:
                out[k] = v
        return out
    if isinstance(row, datetime):
        return row.isoformat()
    return row

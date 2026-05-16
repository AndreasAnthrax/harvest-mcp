"""SQL helpers for HARVEST. One function per logical operation.

All functions take a psycopg connection as the first arg and do NOT
commit — caller is responsible. Idempotent inserts use ON CONFLICT.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable


# ---------------------------------------------------------------------------
# channels
# ---------------------------------------------------------------------------

def add_channel_idempotent(
    conn,
    *,
    channel_id: str,
    handle: str | None,
    title: str,
    description: str | None,
    description_embedding: list[float] | None,
    subscriber_count: int | None,
) -> bool:
    """Insert a channel if missing; update title+description+embedding+subs if present.
    Returns True if a new row was created, False if updated."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO channels (
                channel_id, handle, title, description,
                description_embedding, subscriber_count, is_active
            )
            VALUES (%s, %s, %s, %s, %s, %s, TRUE)
            ON CONFLICT (channel_id) DO UPDATE SET
                handle = EXCLUDED.handle,
                title = EXCLUDED.title,
                description = EXCLUDED.description,
                description_embedding = EXCLUDED.description_embedding,
                subscriber_count = EXCLUDED.subscriber_count
            RETURNING (xmax = 0) AS inserted
            """,
            (channel_id, handle, title, description, description_embedding, subscriber_count),
        )
        row = cur.fetchone()
    return bool(row and row.get("inserted"))


def get_active_channels(conn) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT channel_id, handle, title, last_polled_at "
            "FROM channels WHERE is_active = TRUE "
            "ORDER BY last_polled_at NULLS FIRST"
        )
        return list(cur.fetchall())


def get_channel(conn, channel_id: str) -> dict | None:
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM channels WHERE channel_id = %s", (channel_id,))
        return cur.fetchone()


def update_channel_last_polled(conn, channel_id: str, when: datetime | None = None) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE channels SET last_polled_at = COALESCE(%s, NOW()) WHERE channel_id = %s",
            (when, channel_id),
        )


# ---------------------------------------------------------------------------
# channel_snapshots
# ---------------------------------------------------------------------------

def insert_channel_snapshot(
    conn,
    *,
    channel_id: str,
    subscriber_count: int | None,
    total_views: int | None,
    video_count: int | None,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO channel_snapshots (channel_id, subscriber_count, total_views, video_count) "
            "VALUES (%s, %s, %s, %s)",
            (channel_id, subscriber_count, total_views, video_count),
        )


# ---------------------------------------------------------------------------
# videos
# ---------------------------------------------------------------------------

def get_existing_video_ids(conn, channel_id: str) -> set[str]:
    with conn.cursor() as cur:
        cur.execute("SELECT video_id FROM videos WHERE channel_id = %s", (channel_id,))
        return {r["video_id"] for r in cur.fetchall()}


def insert_video(
    conn,
    *,
    video_id: str,
    channel_id: str,
    title: str,
    title_embedding: list[float] | None,
    published_at: datetime | None,
    duration_sec: int | None,
    is_short: bool | None,
    thumbnail_url: str | None,
) -> bool:
    """Insert a new video. ON CONFLICT DO NOTHING preserves first_seen_at.

    Returns True iff a new row was actually inserted; False if the video
    already existed (ON CONFLICT path). Callers can use the flag to decide
    whether downstream aggregates (e.g. channel_score MV) should be refreshed
    — a stub row inserted as an FK-guard should NOT trigger a refresh because
    its synthetic channel_id would pollute the aggregate.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO videos (
                video_id, channel_id, title, title_embedding,
                published_at, duration_sec, is_short, thumbnail_url
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (video_id) DO NOTHING
            RETURNING video_id
            """,
            (video_id, channel_id, title, title_embedding,
             published_at, duration_sec, is_short, thumbnail_url),
        )
        return cur.fetchone() is not None


# ---------------------------------------------------------------------------
# video_snapshots
# ---------------------------------------------------------------------------

def insert_video_snapshots_batch(
    conn,
    snapshots: Iterable[tuple[str, int | None, int | None, int | None]],
) -> int:
    """Bulk insert (video_id, view_count, like_count, comment_count) tuples.
    Returns count inserted."""
    rows = list(snapshots)
    if not rows:
        return 0
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO video_snapshots (video_id, view_count, like_count, comment_count) "
            "VALUES (%s, %s, %s, %s)",
            rows,
        )
    return len(rows)


# ---------------------------------------------------------------------------
# clip_performance + channel_score (Stage 2.4 will use these via MCP tools)
# ---------------------------------------------------------------------------

def insert_clip_performance(
    conn,
    *,
    video_id: str,
    supoclip_task_id: str,
    render_status: str,
    clip_count: int,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO clip_performance (video_id, supoclip_task_id, render_status, clip_count) "
            "VALUES (%s, %s, %s, %s)",
            (video_id, supoclip_task_id, render_status, clip_count),
        )


def refresh_channel_score(conn) -> None:
    """REFRESH MATERIALIZED VIEW CONCURRENTLY channel_score.
    Requires the unique index Stage 2.1's schema creates."""
    with conn.cursor() as cur:
        cur.execute("REFRESH MATERIALIZED VIEW CONCURRENTLY channel_score")

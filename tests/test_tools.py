"""Unit tests for tools.py — the 6 MCP tool implementations.

Mocks the psycopg cursor and embed_sync. Real SQL correctness verified
by smoke_poll.py end-to-end against the live DB."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

import tools


@pytest.fixture
def fake_conn():
    """A mock connection whose cursor returns canned data."""
    c = MagicMock(name="conn")
    cur = MagicMock(name="cursor")
    # Make `with conn.cursor() as cur:` return our mock cursor
    c.cursor.return_value.__enter__.return_value = cur
    c.cursor.return_value.__exit__.return_value = False
    c.cursor.return_value._cur = cur  # so tests can grab it via .cursor.return_value._cur
    return c


def _cur(fake_conn):
    """Convenience: get the mock cursor from a fake_conn fixture."""
    return fake_conn.cursor.return_value._cur


# ---------------------------------------------------------------------------
# harvest_trends
# ---------------------------------------------------------------------------

def test_harvest_trends_rejects_unknown_metric(fake_conn):
    with pytest.raises(ValueError, match="metric must be one of"):
        tools.harvest_trends(fake_conn, metric="bogus")


def test_harvest_trends_no_niche_runs_simple_query(fake_conn, monkeypatch):
    cur = _cur(fake_conn)
    cur.fetchall.return_value = [
        {"channel_id": "UC1", "handle": "h1", "title": "Foo",
         "subscriber_count": 1000, "last_polled_at": None,
         "views_delta": 5000, "subs_delta": 100},
    ]
    embed_called = MagicMock()
    monkeypatch.setattr(tools, "embed_sync", embed_called)

    out = tools.harvest_trends(fake_conn, metric="views_24h", limit=10)

    assert len(out) == 1
    assert out[0]["channel_id"] == "UC1"
    assert out[0]["views_delta"] == 5000
    embed_called.assert_not_called()  # no niche -> no embedding
    # Verify the executed SQL contains the right ORDER BY
    sql = cur.execute.call_args.args[0]
    assert "views_delta" in sql
    assert "INTERVAL '24 hours'" in sql


def test_harvest_trends_with_niche_embeds_and_filters(fake_conn, monkeypatch):
    cur = _cur(fake_conn)
    cur.fetchall.return_value = []
    fake_emb = [0.1] * 768
    monkeypatch.setattr(tools, "embed_sync", MagicMock(return_value=fake_emb))

    tools.harvest_trends(fake_conn, niche="cooking", metric="subs_48h", limit=20)

    sql = cur.execute.call_args.args[0]
    params = cur.execute.call_args.args[1]
    assert "niche_similarity" in sql
    assert "subs_delta" in sql
    assert "INTERVAL '48 hours'" in sql
    assert params["niche_emb"] == fake_emb
    assert params["limit"] == 20


# ---------------------------------------------------------------------------
# harvest_recent_uploads
# ---------------------------------------------------------------------------

def test_harvest_recent_uploads_returns_url_and_views_per_hour(fake_conn):
    cur = _cur(fake_conn)
    cur.fetchall.return_value = [
        {"video_id": "abc123", "title": "Hot vid", "channel_id": "UC1",
         "channel_title": "Foo", "channel_handle": "foo",
         "published_at": datetime(2026, 5, 10, tzinfo=timezone.utc),
         "duration_sec": 30, "is_short": True, "thumbnail_url": "t.jpg",
         "view_count": 50000, "views_per_hour": 2083.3,
         "url": "https://www.youtube.com/watch?v=abc123"},
    ]

    out = tools.harvest_recent_uploads(fake_conn, within_hours=24, min_views=10000)
    assert len(out) == 1
    assert out[0]["url"] == "https://www.youtube.com/watch?v=abc123"
    assert out[0]["views_per_hour"] == 2083.3
    assert out[0]["published_at"].startswith("2026-05-10")  # ISO-formatted

    sql = cur.execute.call_args.args[0]
    params = cur.execute.call_args.args[1]
    assert "make_interval" in sql
    assert params["within"] == 24
    assert params["min_views"] == 10000
    assert params["channel_ids"] is None


def test_harvest_recent_uploads_with_channel_filter(fake_conn):
    cur = _cur(fake_conn)
    cur.fetchall.return_value = []
    tools.harvest_recent_uploads(fake_conn, channel_ids=["UC1", "UC2"])

    params = cur.execute.call_args.args[1]
    assert params["channel_ids"] == ["UC1", "UC2"]


# ---------------------------------------------------------------------------
# harvest_similar_channels
# ---------------------------------------------------------------------------

def test_harvest_similar_channels_orders_by_distance(fake_conn):
    cur = _cur(fake_conn)
    cur.fetchall.return_value = [
        {"channel_id": "UC2", "handle": "bar", "title": "Bar",
         "subscriber_count": 500, "description": "stuff", "cosine_similarity": 0.85},
        {"channel_id": "UC3", "handle": "baz", "title": "Baz",
         "subscriber_count": 200, "description": "things", "cosine_similarity": 0.72},
    ]
    out = tools.harvest_similar_channels(fake_conn, seed_channel_id="UC1", limit=10)
    assert len(out) == 2
    assert out[0]["cosine_similarity"] > out[1]["cosine_similarity"]

    sql = cur.execute.call_args.args[0]
    params = cur.execute.call_args.args[1]
    assert "<=>" in sql  # pgvector cosine distance operator
    assert params["seed_id"] == "UC1"
    assert params["limit"] == 10


# ---------------------------------------------------------------------------
# harvest_add_channel
# ---------------------------------------------------------------------------

def test_harvest_add_channel_strips_youtube_url_prefix(fake_conn, monkeypatch):
    seed_mock = MagicMock(return_value=("UC1", True))
    monkeypatch.setattr(tools, "_seed_add_channel", seed_mock)

    out = tools.harvest_add_channel(fake_conn, "https://www.youtube.com/@mkbhd/")
    assert out["channel_id"] == "UC1"
    assert out["inserted"] is True
    assert out["action"] == "added"
    # The URL prefix + trailing slash were stripped before delegation
    seed_mock.assert_called_once_with(fake_conn, "@mkbhd")


def test_harvest_add_channel_returns_refreshed_when_already_tracked(fake_conn, monkeypatch):
    monkeypatch.setattr(tools, "_seed_add_channel", MagicMock(return_value=("UC1", False)))
    out = tools.harvest_add_channel(fake_conn, "@mkbhd")
    assert out["inserted"] is False
    assert out["action"] == "refreshed"


# ---------------------------------------------------------------------------
# harvest_channel_detail
# ---------------------------------------------------------------------------

def test_harvest_channel_detail_returns_error_when_missing(fake_conn):
    cur = _cur(fake_conn)
    cur.fetchone.return_value = None
    out = tools.harvest_channel_detail(fake_conn, "UCmissing")
    assert out == {"error": "channel_not_found", "channel_id": "UCmissing"}


def test_harvest_channel_detail_assembles_full_payload(fake_conn):
    cur = _cur(fake_conn)
    # 4 separate cursor calls: channel, trajectory, recent_videos, clip_score
    cur.fetchone.side_effect = [
        {"channel_id": "UC1", "handle": "foo", "title": "Foo",
         "subscriber_count": 1000, "description": "desc",
         "added_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
         "last_polled_at": datetime(2026, 5, 10, tzinfo=timezone.utc),
         "is_active": True},
        {"now": {"subscriber_count": 1000}, "d7": {"subscriber_count": 950},
         "d30": {"subscriber_count": 800}},
        None,  # placeholder — fetchall is the call after this
    ]
    cur.fetchall.return_value = [
        {"video_id": "v1", "title": "Vid 1",
         "published_at": datetime(2026, 5, 8, tzinfo=timezone.utc),
         "duration_sec": 30, "is_short": True, "view_count": 5000},
    ]
    # 4th fetchone for channel_score — return None (no clip data)
    cur.fetchone.side_effect = list(cur.fetchone.side_effect) + [None]

    out = tools.harvest_channel_detail(fake_conn, "UC1")
    assert out["channel"]["channel_id"] == "UC1"
    assert out["trajectory"]["now"]["subscriber_count"] == 1000
    assert out["trajectory"]["7d_ago"]["subscriber_count"] == 950
    assert out["trajectory"]["30d_ago"]["subscriber_count"] == 800
    assert len(out["recent_videos"]) == 1
    assert out["clip_score"] is None


# ---------------------------------------------------------------------------
# harvest_log_clip_performance
# ---------------------------------------------------------------------------

def test_log_clip_performance_rejects_invalid_status(fake_conn):
    with pytest.raises(ValueError, match="render_status must be one of"):
        tools.harvest_log_clip_performance(
            fake_conn, video_id="v1", supoclip_task_id="t1",
            render_status="bogus", clip_count=3,
        )


def test_log_clip_performance_inserts_and_refreshes(fake_conn, monkeypatch):
    # clip_performance.video_id is no longer FK-constrained (see
    # migrations/2026-05-12-drop-clip-performance-video-fk.sql), so the tool
    # writes the telemetry row directly and refreshes channel_score
    # unconditionally — the MV's INNER JOIN filters out any row whose
    # video_id isn't in HARVEST's corpus.
    insert_perf_mock = MagicMock()
    refresh_mock = MagicMock()
    monkeypatch.setattr(tools.queries, "insert_clip_performance", insert_perf_mock)
    monkeypatch.setattr(tools.queries, "refresh_channel_score", refresh_mock)

    out = tools.harvest_log_clip_performance(
        fake_conn, video_id="v1", supoclip_task_id="task-abc",
        render_status="success", clip_count=3,
    )
    assert out["ok"] is True
    assert out["clip_count"] == 3
    insert_perf_mock.assert_called_once()
    refresh_mock.assert_called_once()
    # Two commits: one after clip_performance insert, one after MV refresh
    assert fake_conn.commit.call_count == 2


def test_log_clip_performance_accepts_failed_status(fake_conn, monkeypatch):
    monkeypatch.setattr(tools.queries, "insert_clip_performance", MagicMock())
    monkeypatch.setattr(tools.queries, "refresh_channel_score", MagicMock())
    out = tools.harvest_log_clip_performance(
        fake_conn, video_id="v1", supoclip_task_id="t1",
        render_status="failed", clip_count=0,
    )
    assert out["render_status"] == "failed"


# ---------------------------------------------------------------------------
# harvest_top_comments_for_video
# ---------------------------------------------------------------------------

def _fake_thread_item(author: str, text: str, likes: int, published_at: str) -> dict:
    """Build a commentThreads.list response item shaped like YouTube's API."""
    return {
        "snippet": {
            "topLevelComment": {
                "snippet": {
                    "authorDisplayName": author,
                    "textDisplay": text,
                    "likeCount": likes,
                    "publishedAt": published_at,
                }
            }
        }
    }


def test_top_comments_happy_path_returns_20(monkeypatch):
    fake_items = [
        _fake_thread_item(
            author=f"user{i}",
            text=f"comment {i}",
            likes=100 - i,
            published_at="2026-05-10T12:00:00Z",
        )
        for i in range(20)
    ]
    fake_resp = MagicMock()
    fake_resp.execute.return_value = {"items": fake_items}
    fake_yt = MagicMock()
    fake_yt.commentThreads.return_value.list.return_value = fake_resp
    monkeypatch.setattr(tools, "_client_unused", None, raising=False)
    monkeypatch.setattr(
        "fetchers.youtube_data_api._client", MagicMock(return_value=fake_yt)
    )

    out = tools.harvest_top_comments_for_video(
        "https://www.youtube.com/watch?v=fp-4CIi1jTE",
        max_results=20,
    )

    assert out["video_id"] == "fp-4CIi1jTE"
    assert "fetched_at" in out and out["fetched_at"].startswith("20")
    assert len(out["comments"]) == 20
    first = out["comments"][0]
    assert set(first.keys()) == {"author", "text", "like_count", "published_at"}
    assert first["author"] == "user0"
    assert first["text"] == "comment 0"
    assert first["like_count"] == 100
    assert first["published_at"].startswith("2026-05-10")

    # Confirm relevance ordering + maxResults passed through
    kwargs = fake_yt.commentThreads.return_value.list.call_args.kwargs
    assert kwargs["videoId"] == "fp-4CIi1jTE"
    assert kwargs["order"] == "relevance"
    assert kwargs["maxResults"] == 20
    assert kwargs["textFormat"] == "plainText"
    assert kwargs["part"] == "snippet"


def test_top_comments_quota_exceeded_returns_error_dict(monkeypatch):
    from fetchers.youtube_data_api import QuotaExceededError

    def boom(*a, **kw):
        raise QuotaExceededError("daily quota exhausted")

    monkeypatch.setattr(tools, "get_top_comments", boom)

    out = tools.harvest_top_comments_for_video("fp-4CIi1jTE")

    assert out["error"] == "quota_exceeded"
    assert out["video_id"] == "fp-4CIi1jTE"
    assert "daily quota" in out["detail"]


def test_top_comments_video_not_found_returns_error_dict(monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("HttpError 404 ... videoNotFound")

    monkeypatch.setattr(tools, "get_top_comments", boom)

    out = tools.harvest_top_comments_for_video("fp-4CIi1jTE")
    assert out["error"] == "video_not_found"
    assert out["video_id"] == "fp-4CIi1jTE"


def test_top_comments_comments_disabled_returns_error_dict(monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("HttpError 403 ... commentsDisabled")

    monkeypatch.setattr(tools, "get_top_comments", boom)

    out = tools.harvest_top_comments_for_video("fp-4CIi1jTE")
    assert out["error"] == "comments_disabled"
    assert out["video_id"] == "fp-4CIi1jTE"


def test_top_comments_empty_response_returns_empty_list(monkeypatch):
    monkeypatch.setattr(tools, "get_top_comments", MagicMock(return_value=[]))

    out = tools.harvest_top_comments_for_video("fp-4CIi1jTE", max_results=20)
    assert out["video_id"] == "fp-4CIi1jTE"
    assert out["comments"] == []
    assert "fetched_at" in out


def test_top_comments_invalid_input_returns_error_dict():
    out = tools.harvest_top_comments_for_video("not a youtube url")
    assert out["error"] == "invalid_input"


def test_top_comments_accepts_bare_video_id(monkeypatch):
    monkeypatch.setattr(tools, "get_top_comments", MagicMock(return_value=[]))
    out = tools.harvest_top_comments_for_video("fp-4CIi1jTE")
    assert out["video_id"] == "fp-4CIi1jTE"


def test_top_comments_accepts_youtu_be_short_url(monkeypatch):
    monkeypatch.setattr(tools, "get_top_comments", MagicMock(return_value=[]))
    out = tools.harvest_top_comments_for_video("https://youtu.be/fp-4CIi1jTE")
    assert out["video_id"] == "fp-4CIi1jTE"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def test_serialize_row_converts_datetimes_to_iso():
    dt = datetime(2026, 5, 10, 12, 0, 0, tzinfo=timezone.utc)
    row = {"a": 1, "b": "x", "c": dt}
    out = tools._serialize_row(row)
    assert out["c"].startswith("2026-05-10T12:00:00")
    assert out["a"] == 1


def test_serialize_row_handles_none():
    assert tools._serialize_row(None) is None

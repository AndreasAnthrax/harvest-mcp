"""Integration tests for pollers/. Mocks fetchers + DB + embed; verifies
the orchestration logic in poll_one_channel and the seed loader."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# poll_one_channel orchestration
# ---------------------------------------------------------------------------

@pytest.fixture
def fake_conn():
    """Bare-bones psycopg connection stand-in. Methods are MagicMocks."""
    return MagicMock(name="conn")


@pytest.fixture
def patched_poll(monkeypatch):
    """Patch every external call poll_one_channel touches; return the patches
    so individual tests can configure return values."""
    from pollers import channel_poll
    p = {}
    p["scrapetube"] = MagicMock(return_value=[
        {"video_id": "v1", "title": "Title 1", "thumbnail_url": "t1.jpg"},
        {"video_id": "v2", "title": "Title 2", "thumbnail_url": "t2.jpg"},
    ])
    p["yt_dlp"] = MagicMock(return_value=[])
    p["data_api_videos"] = MagicMock(return_value={
        "v1": {"title": "Title 1", "view_count": 1000, "like_count": 50,
               "comment_count": 5, "duration_sec": 30, "is_short": True,
               "published_at": None},
        "v2": {"title": "Title 2", "view_count": 2000, "like_count": 100,
               "comment_count": 10, "duration_sec": 45, "is_short": True,
               "published_at": None},
    })
    p["data_api_channel"] = MagicMock(return_value={
        "channel_id": "UCabc", "handle": "foo", "title": "Foo", "description": "",
        "subscriber_count": 50000, "total_views": 1000000, "video_count": 200,
    })
    p["embed"] = MagicMock(return_value=[0.1] * 768)
    p["existing"] = MagicMock(return_value=set())  # all videos are new
    p["insert_video"] = MagicMock()
    p["insert_snaps"] = MagicMock(return_value=2)
    p["insert_chan_snap"] = MagicMock()
    p["update_polled"] = MagicMock()

    monkeypatch.setattr(channel_poll.scrapetube_client, "get_channel_videos", p["scrapetube"])
    monkeypatch.setattr(channel_poll.yt_dlp_fallback, "get_channel_videos", p["yt_dlp"])
    monkeypatch.setattr(channel_poll.youtube_data_api, "get_videos_batch", p["data_api_videos"])
    monkeypatch.setattr(channel_poll.youtube_data_api, "get_channel_metadata", p["data_api_channel"])
    monkeypatch.setattr(channel_poll, "embed_sync", p["embed"])
    monkeypatch.setattr(channel_poll.queries, "get_existing_video_ids", p["existing"])
    monkeypatch.setattr(channel_poll.queries, "insert_video", p["insert_video"])
    monkeypatch.setattr(channel_poll.queries, "insert_video_snapshots_batch", p["insert_snaps"])
    monkeypatch.setattr(channel_poll.queries, "insert_channel_snapshot", p["insert_chan_snap"])
    monkeypatch.setattr(channel_poll.queries, "update_channel_last_polled", p["update_polled"])
    return p


def test_poll_one_channel_happy_path(fake_conn, patched_poll):
    from pollers.channel_poll import poll_one_channel
    summary = poll_one_channel(fake_conn, {"channel_id": "UCabc", "title": "Foo"})

    assert summary["videos_seen"] == 2
    assert summary["new_videos"] == 2
    assert summary["embeddings"] == 2
    assert summary["data_api_used"] is True
    assert summary["fell_back_to_yt_dlp"] is False
    assert summary["errors"] == []

    # Verified the right calls happened
    assert patched_poll["scrapetube"].call_count == 1
    assert patched_poll["embed"].call_count == 2
    assert patched_poll["insert_video"].call_count == 2
    assert patched_poll["insert_snaps"].call_count == 1
    assert patched_poll["insert_chan_snap"].call_count == 1
    assert patched_poll["update_polled"].call_count == 1


def test_poll_one_channel_falls_back_to_yt_dlp_on_empty_scrapetube(fake_conn, patched_poll):
    from pollers.channel_poll import poll_one_channel
    patched_poll["scrapetube"].return_value = []  # scrapetube returns nothing
    patched_poll["yt_dlp"].return_value = [
        {"video_id": "v3", "title": "From yt-dlp", "thumbnail_url": None},
    ]

    summary = poll_one_channel(fake_conn, {"channel_id": "UCabc", "title": "Foo"})

    assert summary["fell_back_to_yt_dlp"] is True
    assert summary["videos_seen"] == 1
    assert patched_poll["yt_dlp"].call_count == 1


def test_poll_one_channel_disables_data_api_on_quota_exhaustion(fake_conn, patched_poll):
    from pollers.channel_poll import poll_one_channel
    from fetchers.youtube_data_api import QuotaExceededError

    patched_poll["data_api_videos"].side_effect = QuotaExceededError("quota")
    summary = poll_one_channel(fake_conn, {"channel_id": "UCabc", "title": "Foo"})

    assert summary["data_api_used"] is False
    assert "data_api_quota_exceeded" in summary["errors"]
    # No video_snapshots inserted (no stats to insert)
    assert patched_poll["insert_snaps"].call_count == 0


def test_poll_one_channel_skips_when_no_videos_found(fake_conn, patched_poll):
    from pollers.channel_poll import poll_one_channel
    patched_poll["scrapetube"].return_value = []
    patched_poll["yt_dlp"].return_value = []

    summary = poll_one_channel(fake_conn, {"channel_id": "UCabc", "title": "Foo"})

    assert summary["videos_seen"] == 0
    assert patched_poll["insert_video"].call_count == 0
    assert patched_poll["update_polled"].call_count == 0


def test_poll_one_channel_existing_videos_only_get_snapshots(fake_conn, patched_poll):
    from pollers.channel_poll import poll_one_channel
    patched_poll["existing"].return_value = {"v1", "v2"}  # both already known
    summary = poll_one_channel(fake_conn, {"channel_id": "UCabc", "title": "Foo"})

    assert summary["new_videos"] == 0
    assert summary["embeddings"] == 0
    assert patched_poll["embed"].call_count == 0
    assert patched_poll["insert_video"].call_count == 0
    # Snapshots still inserted for existing videos
    assert patched_poll["insert_snaps"].call_count == 1


def test_poll_one_channel_embed_failure_does_not_abort(fake_conn, patched_poll):
    """If embedding fails for one video, we still insert the row (with NULL
    embedding) and continue with the next video."""
    from pollers.channel_poll import poll_one_channel
    patched_poll["embed"].side_effect = [RuntimeError("polyllm down"), [0.2] * 768]

    summary = poll_one_channel(fake_conn, {"channel_id": "UCabc", "title": "Foo"})

    assert summary["embeddings"] == 1  # only second succeeded
    assert any("embed:" in e for e in summary["errors"])
    # Both videos still got inserted
    assert patched_poll["insert_video"].call_count == 2


# ---------------------------------------------------------------------------
# seed.add_channel
# ---------------------------------------------------------------------------

def test_seed_add_channel_inserts_with_description_embedding(monkeypatch, fake_conn):
    from pollers import seed

    fake_meta = {
        "channel_id": "UCabc", "handle": "foo", "title": "Foo Channel",
        "description": "All about foo.", "subscriber_count": 100000,
        "total_views": 5000000, "video_count": 250,
    }
    monkeypatch.setattr(seed.youtube_data_api, "get_channel_metadata",
                        MagicMock(return_value=fake_meta))
    monkeypatch.setattr(seed, "embed_sync", MagicMock(return_value=[0.3] * 768))

    add_idem = MagicMock(return_value=True)
    insert_snap = MagicMock()
    monkeypatch.setattr(seed.queries, "add_channel_idempotent", add_idem)
    monkeypatch.setattr(seed.queries, "insert_channel_snapshot", insert_snap)

    cid, inserted = seed.add_channel(fake_conn, "@foo")
    assert cid == "UCabc"
    assert inserted is True
    assert add_idem.call_count == 1
    assert insert_snap.call_count == 1
    # The embedding made it into the call
    kwargs = add_idem.call_args.kwargs
    assert kwargs["channel_id"] == "UCabc"
    assert kwargs["description_embedding"] is not None
    assert len(kwargs["description_embedding"]) == 768


def test_seed_add_channel_handles_missing_description(monkeypatch, fake_conn):
    """Empty description -> None embedding, still inserts."""
    from pollers import seed

    fake_meta = {
        "channel_id": "UCabc", "handle": "foo", "title": "Foo",
        "description": "", "subscriber_count": 100, "total_views": 1, "video_count": 1,
    }
    monkeypatch.setattr(seed.youtube_data_api, "get_channel_metadata",
                        MagicMock(return_value=fake_meta))
    embed_mock = MagicMock(return_value=[0.0] * 768)
    monkeypatch.setattr(seed, "embed_sync", embed_mock)
    monkeypatch.setattr(seed.queries, "add_channel_idempotent", MagicMock(return_value=True))
    monkeypatch.setattr(seed.queries, "insert_channel_snapshot", MagicMock())

    seed.add_channel(fake_conn, "@foo")
    assert embed_mock.call_count == 0  # never embedded since desc was empty


# ---------------------------------------------------------------------------
# seed._parse_seed_file — markdown-aware --from-file parsing
# ---------------------------------------------------------------------------

def test_parse_seed_file_txt_one_per_line(tmp_path):
    """`.txt` files: one handle per line, # comments and blanks skipped."""
    p = tmp_path / "seeds.txt"
    p.write_text("@mkbhd\n# a comment\n\nUCabc\n")
    from pollers.seed import _parse_seed_file
    assert _parse_seed_file(str(p)) == ["@mkbhd", "UCabc"]


def test_parse_seed_file_markdown_only_fenced_blocks(tmp_path):
    """`.md` files: only fenced code-block contents are parsed; prose, headings,
    and table rows outside fences are ignored."""
    p = tmp_path / "seeds.md"
    p.write_text(
        "# Heading\n"
        "Some prose with @notahandle in it.\n"
        "\n"
        "| col | col |\n"
        "|-----|-----|\n"
        "| row | row |\n"
        "\n"
        "```\n"
        "@mkbhd\n"
        "UCBJycsmduvYEL83R_U4JriQ\n"
        "# comment inside fence\n"
        "```\n"
        "More prose @alsonothandle.\n"
        "\n"
        "```text\n"
        "@second_block\n"
        "```\n"
    )
    from pollers.seed import _parse_seed_file
    assert _parse_seed_file(str(p)) == [
        "@mkbhd", "UCBJycsmduvYEL83R_U4JriQ", "@second_block",
    ]


def test_parse_seed_file_markdown_filters_shell_commands_in_bash_fence(tmp_path):
    """A bash fence mixing handles + shell commands: only handle/UC lines
    survive. Shell commands (cd, psql, .venv) are dropped by the strict
    handle regex applied inside markdown fences."""
    p = tmp_path / "seeds.md"
    p.write_text(
        "# Bulk add\n"
        "Run the seeder:\n"
        "\n"
        "```bash\n"
        "cd ~/.openclaw/workspace/harvest\n"
        ".venv/bin/python -m pollers.seed @mkbhd\n"
        "psql -d harvest -c 'SELECT * FROM channels;'\n"
        "@goodhandle\n"
        "UCBJycsmduvYEL83R_U4JriQ\n"
        "@another_one\n"
        "```\n"
    )
    from pollers.seed import _parse_seed_file
    assert _parse_seed_file(str(p)) == [
        "@goodhandle",
        "UCBJycsmduvYEL83R_U4JriQ",
        "@another_one",
    ]

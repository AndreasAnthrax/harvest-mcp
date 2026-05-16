"""Tests for fetchers/. All external calls (scrapetube, googleapiclient,
subprocess) are mocked; no network."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from fetchers import scrapetube_client, youtube_data_api, yt_dlp_fallback


# ---------------------------------------------------------------------------
# scrapetube_client
# ---------------------------------------------------------------------------

def test_scrapetube_extract_title_handles_runs_shape():
    raw = {"videoId": "abc", "title": {"runs": [{"text": "Hello "}, {"text": "world"}]}}
    assert scrapetube_client._extract_title(raw) == "Hello world"


def test_scrapetube_extract_title_handles_simpleText_shape():
    raw = {"videoId": "abc", "title": {"simpleText": "Just a title"}}
    assert scrapetube_client._extract_title(raw) == "Just a title"


def test_scrapetube_extract_title_handles_str_fallback():
    assert scrapetube_client._extract_title({"title": "literal"}) == "literal"
    assert scrapetube_client._extract_title({}) == ""


def test_scrapetube_extract_thumbnail_picks_largest():
    raw = {"thumbnail": {"thumbnails": [
        {"url": "small.jpg", "width": 120},
        {"url": "large.jpg", "width": 1280},
    ]}}
    assert scrapetube_client._extract_thumbnail(raw) == "large.jpg"


def test_scrapetube_get_channel_videos_yields_normalized_dicts():
    fake_iter = iter([
        {"videoId": "v1", "title": {"runs": [{"text": "T1"}]},
         "thumbnail": {"thumbnails": [{"url": "t1.jpg"}]}},
        {"videoId": "v2", "title": {"simpleText": "T2"}, "thumbnail": {"thumbnails": []}},
    ])
    with patch.object(scrapetube_client.scrapetube, "get_channel", return_value=fake_iter):
        result = scrapetube_client.get_channel_videos("UCxxxx", limit=5)
    assert len(result) == 2
    assert result[0]["video_id"] == "v1"
    assert result[0]["title"] == "T1"
    assert result[0]["thumbnail_url"] == "t1.jpg"
    assert result[1]["title"] == "T2"
    assert result[1]["thumbnail_url"] is None


# ---------------------------------------------------------------------------
# youtube_data_api parsers
# ---------------------------------------------------------------------------

def test_parse_iso8601_duration_minutes_seconds():
    assert youtube_data_api._parse_iso8601_duration("PT1M30S") == 90
    assert youtube_data_api._parse_iso8601_duration("PT45S") == 45
    assert youtube_data_api._parse_iso8601_duration("PT1H2M3S") == 3723
    assert youtube_data_api._parse_iso8601_duration(None) is None
    assert youtube_data_api._parse_iso8601_duration("not-a-duration") is None


def test_parse_iso8601_datetime_returns_utc():
    dt = youtube_data_api._parse_iso8601_datetime("2026-05-10T12:34:56Z")
    assert dt is not None
    assert dt.tzinfo is not None
    assert dt.year == 2026 and dt.hour == 12


def test_to_int_handles_strings_and_none():
    assert youtube_data_api._to_int("42") == 42
    assert youtube_data_api._to_int(42) == 42
    assert youtube_data_api._to_int(None) is None
    assert youtube_data_api._to_int("not-a-number") is None


def test_parse_video_marks_short_at_or_below_180s():
    item = {
        "id": "vid1",
        "snippet": {"title": "Short", "publishedAt": "2026-05-10T00:00:00Z"},
        "statistics": {"viewCount": "1000", "likeCount": "100", "commentCount": "5"},
        "contentDetails": {"duration": "PT45S"},
    }
    out = youtube_data_api._parse_video(item)
    assert out["is_short"] is True
    assert out["duration_sec"] == 45
    assert out["view_count"] == 1000


def test_parse_video_long_form_not_short():
    item = {
        "id": "vid2",
        "snippet": {"title": "Long video", "publishedAt": "2026-05-10T00:00:00Z"},
        "statistics": {"viewCount": "999999"},
        "contentDetails": {"duration": "PT15M30S"},
    }
    out = youtube_data_api._parse_video(item)
    assert out["is_short"] is False
    assert out["duration_sec"] == 930


def test_parse_channel_extracts_handle_and_stats():
    item = {
        "id": "UCxxxx",
        "snippet": {"title": "Foo", "description": "bar baz", "customUrl": "@foochannel"},
        "statistics": {"subscriberCount": "12345", "viewCount": "999999", "videoCount": "100"},
    }
    out = youtube_data_api._parse_channel(item)
    assert out["channel_id"] == "UCxxxx"
    assert out["handle"] == "foochannel"
    assert out["subscriber_count"] == 12345
    assert out["total_views"] == 999999
    assert out["video_count"] == 100


def test_looks_like_channel_id_uc_pattern():
    assert youtube_data_api._looks_like_channel_id("UC" + "a" * 22)
    assert not youtube_data_api._looks_like_channel_id("@mkbhd")
    assert not youtube_data_api._looks_like_channel_id("UCshort")


def test_chunks_splits_correctly():
    out = list(youtube_data_api._chunks(list(range(125)), 50))
    assert len(out) == 3
    assert len(out[0]) == 50 and len(out[2]) == 25


# ---------------------------------------------------------------------------
# yt_dlp_fallback
# ---------------------------------------------------------------------------

def test_yt_dlp_get_channel_videos_parses_flat_playlist(monkeypatch):
    fake_stdout = '{"entries": [{"id": "v1", "title": "T1", "thumbnails": [{"url": "t.jpg"}]}, {"id": "v2", "title": "T2"}]}'
    monkeypatch.setattr(yt_dlp_fallback.shutil, "which", lambda _: "/usr/bin/yt-dlp")

    fake_run = MagicMock(return_value=MagicMock(stdout=fake_stdout, returncode=0))
    monkeypatch.setattr(yt_dlp_fallback.subprocess, "run", fake_run)

    out = yt_dlp_fallback.get_channel_videos("UCabc", limit=10)
    assert len(out) == 2
    assert out[0]["video_id"] == "v1"
    assert out[0]["thumbnail_url"] == "t.jpg"


def test_yt_dlp_returns_empty_on_called_process_error(monkeypatch):
    import subprocess
    monkeypatch.setattr(yt_dlp_fallback.shutil, "which", lambda _: "/usr/bin/yt-dlp")

    def boom(*a, **kw):
        raise subprocess.CalledProcessError(1, a[0], stderr="404")

    monkeypatch.setattr(yt_dlp_fallback.subprocess, "run", boom)
    assert yt_dlp_fallback.get_channel_videos("UCabc") == []


def test_yt_dlp_not_installed_raises():
    with patch.object(yt_dlp_fallback.shutil, "which", return_value=None):
        with pytest.raises(yt_dlp_fallback.YtDlpNotInstalled):
            yt_dlp_fallback._yt_dlp_path()

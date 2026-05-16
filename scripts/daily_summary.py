#!/usr/bin/env python3
"""
harvest/scripts/daily_summary.py

Stage 6 — Daily operating loop. Runs at 9 AM US/Eastern via cron.

Surfaces top-3 HARVEST candidates via osascript notification + log file +
Discord webhook (if HARVEST_DISCORD_WEBHOOK is set). All three channels fire
on every outcome; Discord is best-effort silent (failure must never break the
daily fire — same pattern as Stage 4's HARVEST logging contract).

Dedupes against:
  1. clip_performance (Stage 4 log): video_ids SupoClip processed in last 7 days
  2. State file (harvest/state/daily_summary_seen.json): video_ids surfaced in last 48h

Failure modes:
  - HARVEST poll log mtime >12h → "HARVEST stale" notification, exit 0
  - DB import / connection error → "DB unreachable" notification, exit 2
  - Empty candidate set after dedup → "No new candidates" notification, exit 0

Exit codes:
  0 — success, or known-soft-failure (stale poll / empty post-dedup)
  2 — DB unreachable / unrecoverable failure

Usage (manual):
    /Users/andydominguez/.openclaw/workspace/harvest/.venv/bin/python \\
      /Users/andydominguez/.openclaw/workspace/harvest/scripts/daily_summary.py

Usage (cron, installed via apply step 5):
    TZ=America/New_York 0 9 * * * /usr/bin/caffeinate -i <venv>/bin/python <root>/scripts/daily_summary.py

@jarvis-status   stable
@jarvis-purpose  Daily 9AM surfacing of HARVEST top-3 candidates via macOS notification
@jarvis-warning  Do not couple this to OpenClaw gateway (Telegram) — see
                 work/proposed/operational-tuning/telegram-notification-channel/
@jarvis-why      Phase 2 Stage 6 close-out; semi-automated human-in-loop daily surface
@jarvis-next     Cron fires 9AM ET tomorrow; verify via crontab -l and log
@jarvis-verify   python daily_summary.py → osascript banner + log file populated
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

# .env loader (optional) so HARVEST_DISCORD_WEBHOOK in harvest/.env is read
# without requiring the cron line to source it. Mirrors db/connection.py.
try:
    from dotenv import load_dotenv  # type: ignore[import-not-found]
    _env_path = Path(__file__).resolve().parent.parent / ".env"
    if _env_path.exists():
        load_dotenv(_env_path)
except ImportError:
    pass

HARVEST_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = HARVEST_ROOT / "logs"
STATE_DIR = HARVEST_ROOT / "state"
STATE_FILE = STATE_DIR / "daily_summary_seen.json"

DEDUP_WINDOW_HOURS = 48
STALE_POLL_THRESHOLD_HOURS = 12
CLIP_PERF_WINDOW_DAYS = 7
TOP_N = 3

DISCORD_WEBHOOK_ENV = "HARVEST_DISCORD_WEBHOOK"
DISCORD_MAX_CONTENT = 2000  # Discord's per-message content cap
DISCORD_TIMEOUT_SEC = 10

# Ensure HARVEST imports resolve when invoked from cron (no shell cwd).
sys.path.insert(0, str(HARVEST_ROOT))

LOG_DIR.mkdir(parents=True, exist_ok=True)
STATE_DIR.mkdir(parents=True, exist_ok=True)

LOG_PATH = LOG_DIR / f"daily_summary-{datetime.now().strftime('%Y-%m-%d')}.log"
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler(LOG_PATH), logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("daily_summary")


def notify(message: str, title: str = "HARVEST daily-3", sound: str = "Glass") -> None:
    """Fire macOS notification via osascript. Truncates body to banner width."""
    msg = message[:240]
    escaped = msg.replace("\\", "\\\\").replace('"', '\\"')
    cmd = [
        "osascript", "-e",
        f'display notification "{escaped}" with title "{title}" sound name "{sound}"',
    ]
    try:
        subprocess.run(cmd, check=False, timeout=5)
        log.info(f"osascript fired: title={title!r} msg={msg!r}")
    except Exception as e:
        log.warning(f"osascript failed: {e}")


def post_to_discord(message: str) -> None:
    """Best-effort POST to HARVEST_DISCORD_WEBHOOK. Silent fail by design —
    Discord failures must never break the daily fire. Matches Stage 4's
    best-effort HARVEST-logging contract pattern.

    Failure modes (all log + return, never raise):
      - Env var unset → INFO log, skip
      - Network error / DNS / timeout → WARNING log, skip
      - HTTP 429 (rate limited) → WARNING log, skip (no retry storm)
      - HTTP 4xx (invalid URL / bad payload) → WARNING log, skip
      - HTTP 5xx (Discord down) → WARNING log, skip
    """
    webhook_url = os.environ.get(DISCORD_WEBHOOK_ENV)
    if not webhook_url:
        log.info(f"{DISCORD_WEBHOOK_ENV} not set, skipping Discord post")
        return

    content = message
    if len(content) > DISCORD_MAX_CONTENT:
        content = content[:DISCORD_MAX_CONTENT - 3] + "..."

    payload = json.dumps({"content": content}).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "harvest-daily-summary/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=DISCORD_TIMEOUT_SEC) as resp:
            log.info(f"Discord post OK (status={resp.status})")
    except urllib.error.HTTPError as e:
        if e.code == 429:
            log.warning("Discord rate limited (429), skipping (no retry)")
        else:
            log.warning(f"Discord post failed: HTTPError {e.code}: {e.reason}")
    except Exception as e:
        log.warning(f"Discord post failed ({type(e).__name__}): {e}")


def format_discord_top3(top3: list[dict], date_str: str) -> str:
    """Mobile-friendly Discord format per Andy's spec.
    YouTube URLs auto-unfurl into preview embeds on Discord clients."""
    lines = [
        f"📊 HARVEST Daily — {date_str}",
        "─────",
        f"✅ {len(top3)} candidates surfaced",
        "",
    ]
    for i, c in enumerate(top3, start=1):
        title = (c.get("title") or "").strip() or "(untitled)"
        if len(title) > 100:
            title = title[:97] + "..."
        channel = c.get("channel_handle") or c.get("channel_title") or "?"
        vph_raw = c.get("views_per_hour")
        if vph_raw is not None:
            vph_str = f"{int(vph_raw):,} v/hr"
        else:
            vph_str = f"{int(c.get('view_count') or 0):,} v"
        url = c.get("url") or f"https://www.youtube.com/watch?v={c.get('video_id')}"
        lines.append(f"{i}. {title}")
        lines.append(f"   {channel} · {vph_str}")
        lines.append(f"   {url}")
        if i < len(top3):
            lines.append("")
    return "\n".join(lines)


def load_seen() -> dict:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception as e:
        log.warning(f"State file unreadable, starting fresh: {e}")
        return {}


def save_seen(seen: dict) -> None:
    STATE_FILE.write_text(json.dumps(seen, indent=2, sort_keys=True))


def prune_seen(seen: dict) -> dict:
    """Drop state-file entries older than DEDUP_WINDOW_HOURS."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=DEDUP_WINDOW_HOURS)
    pruned = {}
    for vid, ts_str in seen.items():
        try:
            ts = datetime.fromisoformat(ts_str)
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if ts > cutoff:
                pruned[vid] = ts_str
        except Exception:
            continue
    return pruned


def check_poll_freshness():
    """Returns (is_fresh, hours_since_last_poll). Hours is None if no poll log found."""
    logs = sorted(LOG_DIR.glob("poll-*.log"), reverse=True)
    if not logs:
        return False, None
    latest_mtime = datetime.fromtimestamp(logs[0].stat().st_mtime, tz=timezone.utc)
    age_hours = (datetime.now(timezone.utc) - latest_mtime).total_seconds() / 3600
    return age_hours < STALE_POLL_THRESHOLD_HOURS, age_hours


def fetch_processed_video_ids(conn) -> set:
    """Pull video_ids from clip_performance logged in last CLIP_PERF_WINDOW_DAYS days."""
    sql = """
        SELECT DISTINCT video_id FROM clip_performance
        WHERE rendered_at > NOW() - make_interval(days => %s)
    """
    with conn.cursor() as cur:
        cur.execute(sql, (CLIP_PERF_WINDOW_DAYS,))
        return {row["video_id"] for row in cur.fetchall()}


def fetch_candidates_3tier(conn) -> list[dict]:
    """3-tier fallback: tight floor → loose floor → trends + channel_detail."""
    import tools  # type: ignore[import-not-found]

    rows = tools.harvest_recent_uploads(conn, within_hours=24, min_views=10000)
    if rows:
        log.info(f"Tier-1 (within_hours=24, min_views=10000): {len(rows)} candidates")
        return rows

    rows = tools.harvest_recent_uploads(conn, within_hours=24, min_views=1000)
    if rows:
        log.info(f"Tier-2 (within_hours=24, min_views=1000): {len(rows)} candidates")
        return rows

    trends = tools.harvest_trends(conn, metric="views_24h", limit=5)
    if not trends:
        log.info("Tier-3 (trends): no trending channels — corpus may be cold")
        return []
    seed = trends[0]
    log.info(f"Tier-3 fallback via top channel {seed.get('handle')}")
    detail = tools.harvest_channel_detail(conn, channel_id=seed["channel_id"])
    recent = detail.get("recent_videos", []) if isinstance(detail, dict) else []
    reshaped = []
    for v in recent[:20]:
        vid = v.get("video_id")
        if not vid:
            continue
        reshaped.append({
            "video_id": vid,
            "title": v.get("title", ""),
            "channel_handle": seed.get("handle"),
            "channel_title": seed.get("title"),
            "view_count": v.get("view_count") or v.get("views"),
            "views_per_hour": None,
            "url": f"https://www.youtube.com/watch?v={vid}",
        })
    return reshaped


def format_top3(candidates: list[dict]) -> str:
    """Format per Andy's Q2 spec: '<n>. <title> — <channel> — <vph>v/hr — <url>'"""
    if not candidates:
        return "(no candidates)"
    lines = []
    for i, c in enumerate(candidates[:TOP_N], start=1):
        title = (c.get("title") or "").strip() or "(untitled)"
        if len(title) > 70:
            title = title[:67] + "..."
        channel = c.get("channel_handle") or c.get("channel_title") or "?"
        vph_raw = c.get("views_per_hour")
        if vph_raw is not None:
            vph_str = f"{int(vph_raw):,}v/hr"
        else:
            vph_str = f"{int(c.get('view_count') or 0):,}v"
        url = c.get("url") or f"https://www.youtube.com/watch?v={c.get('video_id')}"
        lines.append(f"{i}. {title} — {channel} — {vph_str} — {url}")
    return "\n".join(lines)


def main() -> int:
    log.info("=" * 60)
    log.info(f"Daily summary starting — {datetime.now(timezone.utc).isoformat()}")
    log.info(f"HARVEST_ROOT={HARVEST_ROOT}")

    # Step 1: Poll freshness
    fresh, age = check_poll_freshness()
    if not fresh:
        age_str = f"{age:.1f} hours ago" if age is not None else "never (no poll log)"
        msg = f"HARVEST stale — last poll {age_str}. No candidates surfaced."
        log.warning(msg)
        notify(msg, title="HARVEST stale")
        post_to_discord(f"⚠️ HARVEST stale — last poll {age_str}. No candidates today.")
        return 0
    log.info(f"HARVEST poll freshness OK ({age:.1f}h since last poll)")

    # Step 2: DB import + connection
    try:
        from db.connection import conn as _conn  # type: ignore[import-not-found]
    except Exception as e:
        msg = "Daily summary skipped — HARVEST DB unreachable. Check Postgres."
        log.error(f"{msg} (import: {type(e).__name__}: {e})")
        notify(msg, title="HARVEST DB unreachable")
        post_to_discord("🔴 HARVEST DB unreachable. Check Postgres.")
        return 2

    try:
        with _conn() as c:
            processed = fetch_processed_video_ids(c)
            log.info(f"clip_performance dedup set: {len(processed)} ids (last {CLIP_PERF_WINDOW_DAYS}d)")
            candidates = fetch_candidates_3tier(c)
    except Exception as e:
        msg = "Daily summary skipped — HARVEST DB unreachable. Check Postgres."
        log.error(f"{msg} (query: {type(e).__name__}: {e})")
        notify(msg, title="HARVEST DB unreachable")
        post_to_discord("🔴 HARVEST DB unreachable. Check Postgres.")
        return 2

    log.info(f"Pre-dedup candidates: {len(candidates)}")

    # Step 3: Dedup
    seen = prune_seen(load_seen())
    log.info(f"State-file dedup set (pruned): {len(seen)} ids (last {DEDUP_WINDOW_HOURS}h)")
    deduped = [
        c for c in candidates
        if c.get("video_id") not in processed
        and c.get("video_id") not in seen
    ]
    log.info(f"Post-dedup candidates: {len(deduped)}")

    if not deduped:
        msg = "No new candidates today — corpus quiet or all recent already processed."
        log.info(msg)
        notify(msg, title="HARVEST daily-3")
        post_to_discord(f"📭 {msg}")
        return 0

    # Step 4: Top-N + surface
    top3 = deduped[:TOP_N]
    body = format_top3(top3)
    log.info("-" * 40)
    log.info("DAILY TOP-3:")
    for line in body.splitlines():
        log.info(line)
    log.info("-" * 40)

    summary = f"{len(top3)} new candidates ready. See log: {LOG_PATH.name}"
    notify(summary)
    discord_date = datetime.now().strftime("%Y-%m-%d")
    post_to_discord(format_discord_top3(top3, discord_date))

    # Step 5: State-file stamp
    now_iso = datetime.now(timezone.utc).isoformat()
    for c in top3:
        vid = c.get("video_id")
        if vid:
            seen[vid] = now_iso
    save_seen(seen)
    log.info(f"State file updated: {STATE_FILE}")

    log.info("Daily summary complete.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        log.exception(f"Unhandled exception: {e}")
        notify(f"Daily summary CRASHED — {type(e).__name__}: {e}", title="HARVEST crash")
        post_to_discord(f"💥 Daily summary CRASHED — {type(e).__name__}: {e}")
        sys.exit(2)

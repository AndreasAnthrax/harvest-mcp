"""Seed loader. Adds channels to HARVEST's watchlist.

`add_channel(c, channel_input)` is the shared function that Stage 2.4's
`harvest_add_channel` MCP tool will also import. Idempotent — calling
twice with the same handle/id is a no-op-update.

CLI:
    python -m pollers.seed @mkbhd UCJ24N4O0bP7LGLBDvye7oCA
    python -m pollers.seed --from-file work/proposed/harvest-seed-channels.txt
    python -m pollers.seed --from-file work/proposed/harvest-seed-channels.md
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
from typing import Iterable

from db.connection import conn
from db import queries
from embeddings import embed_sync
from fetchers import youtube_data_api

log = logging.getLogger("harvest.seed")


def add_channel(c, channel_input: str) -> tuple[str, bool]:
    """Resolve a channel by handle/id, fetch metadata, embed description, insert.

    Returns (channel_id, was_inserted). was_inserted=False means the
    channel was already tracked and got an in-place metadata refresh.
    """
    meta = youtube_data_api.get_channel_metadata(channel_input)
    desc = meta.get("description") or ""
    desc_emb = None
    if desc.strip():
        try:
            desc_emb = embed_sync(desc[:2000])  # cap to avoid huge embeds
        except Exception as e:
            log.warning("embed failed for %s: %s — inserting without embedding",
                        meta["channel_id"], e)

    inserted = queries.add_channel_idempotent(
        c,
        channel_id=meta["channel_id"],
        handle=meta["handle"],
        title=meta["title"],
        description=desc,
        description_embedding=desc_emb,
        subscriber_count=meta["subscriber_count"],
    )
    queries.insert_channel_snapshot(
        c,
        channel_id=meta["channel_id"],
        subscriber_count=meta["subscriber_count"],
        total_views=meta["total_views"],
        video_count=meta["video_count"],
    )
    c.commit()
    return meta["channel_id"], inserted


def add_channels_bulk(targets: Iterable[str]) -> dict:
    """Run add_channel for each target. Returns {ok: int, failed: int, results: [...]}."""
    results = []
    ok = 0
    failed = 0
    with conn() as c:
        for t in targets:
            try:
                cid, inserted = add_channel(c, t)
                verb = "added" if inserted else "refreshed"
                log.info("  %s %s -> %s", verb, t, cid)
                results.append({"input": t, "channel_id": cid, "inserted": inserted})
                ok += 1
            except Exception as e:
                log.error("  ! %s failed: %s", t, e)
                results.append({"input": t, "error": str(e)})
                failed += 1
    return {"ok": ok, "failed": failed, "results": results}


# Matches a YouTube handle (@name) or a 24-char UC channel ID. Applied to
# markdown-fenced lines only, to drop shell commands that share a fence with
# real handles (e.g. a ```bash block with cd/psql plus @handle examples).
_HANDLE_RE = re.compile(r"^(@\w+|UC[\w-]{22})$")


def _parse_seed_file(path: str) -> list[str]:
    """Parse a seed file into a list of channel handles/IDs.

    - `.md` files: only lines inside fenced code blocks (```...```) are parsed.
      Everything outside fences (prose, tables, headings) is ignored, and
      inside a fence each surviving line must match `_HANDLE_RE` to be kept.
      That filters shell commands out of ```bash blocks while preserving
      handle/UC examples in the same fence.
    - Any other extension: every non-blank, non-#-prefixed line is a handle
      (permissive — accepts URLs, handles, and UC IDs as documented).

    In both modes, blank lines and lines starting with `#` are skipped.
    """
    ext = os.path.splitext(path)[1].lower()
    is_markdown = ext == ".md"
    targets: list[str] = []
    in_fence = False
    with open(path) as f:
        for raw in f:
            line = raw.rstrip("\n")
            if is_markdown and line.lstrip().startswith("```"):
                in_fence = not in_fence
                continue
            if is_markdown and not in_fence:
                continue
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if is_markdown and not _HANDLE_RE.match(stripped):
                continue
            targets.append(stripped)
    return targets


def _cli() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description="Seed HARVEST with channels.")
    parser.add_argument("channels", nargs="*", help="channel handles or UC ids")
    parser.add_argument("--from-file", help="path to a seed file (.txt: one handle per line; .md: only fenced code blocks parsed)")
    args = parser.parse_args()

    targets = list(args.channels)
    if args.from_file:
        targets.extend(_parse_seed_file(args.from_file))

    if not targets:
        print("error: no channels provided", file=sys.stderr)
        return 1

    log.info("seeding %d channel(s)", len(targets))
    summary = add_channels_bulk(targets)
    log.info("done: %d added/refreshed, %d failed", summary["ok"], summary["failed"])
    return 0 if summary["failed"] == 0 else 2


if __name__ == "__main__":
    sys.exit(_cli())

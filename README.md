# HARVEST build proposal — ALL STAGES COMPLETE

**Date:** 2026-05-10
**Stages:**
  - 2.2b — embeddings client (✅ 7 tests + live smoke)
  - 2.3 — channel poller + seed loader (✅ 24 tests + `smoke_fetchers.py`)
  - 2.4 — FastMCP server with 6 tools (✅ 15 tests + tool registration)
  - 2.5 — SKILL.md (✅ 268 lines)
  - 3 — End-to-end smoke + 50-channel seed proposal (✅ this update)
**Status:** READY FOR BATCH MOVE to `~/.openclaw/workspace/harvest/`

## Stage 3 verification (2026-05-10)

- [x] `psql -d harvest -c '\dt'` → 5 tables (channels, channel_snapshots, videos, video_snapshots, clip_performance) + `channel_score` materialized view
- [x] `python scripts/smoke_poll.py` → seeded 5 channels (MrBeast / MarkRober / MattRife / dudeperfect / PeterMcKinnon), polled all in **18.6 s**, 40 videos discovered, 40 embeddings written. MattRife correctly handled with "no videos found from any source — skipping channel" (channel has no recent shorts).
- [x] `python scripts/smoke_tools.py` → all 6 MCP tools round-tripped against live DB. The feedback loop verified: fake `harvest_log_clip_performance(success, clip_count=3)` inserted a row + refreshed `channel_score` → MrBeast now shows `success_rate: 1.0, clip_attempts: 1, avg_clips_when_success: 3.0`.
- [x] `python scripts/generate_seed_proposal.py` → 182 candidate channels collected via 4 search.list queries → filtered to 51 (subs 10K–5M, English-leaning, ≥100K-view recent short) → top 50 written to `work/proposed/harvest-seed-channels.md` for Andy's review.
- [x] DB state: **5 channels, 40 videos, 14 channel_snapshots, 40 video_snapshots, 1 clip_performance row, 1 channel_score row** — matches expected.

## Live finding (Stage 3)

**`.env` had `HARVEST_DB_DSN=postgresql://...`** (literal three dots —
looked like a paste-template artifact). Replaced with the working
`postgresql:///harvest?host=/tmp` (Homebrew Postgres Unix socket on
macOS). Updated `.env.example` to ship the working form so future
installs don't trip on this. `db/connection.py` default also updated.

## Install destinations (when batch-moved)

| Source (here) | Destination |
|---|---|
| `harvest-build/{db,fetchers,pollers,embeddings,tools.py,server.py,pyproject.toml,.env*}` | `~/.openclaw/workspace/harvest/` |
| `harvest-build/SKILL.md` | `~/.openclaw/skills/harvest/SKILL.md` (separate dir per OpenClaw convention) |
| `harvest-build/scripts/CRON_INSTALL.md` | stays in `work/proposed/` — manual checklist, never installed automatically |
| `harvest-build/tests/`, `harvest-build/scripts/smoke_*.py` | `~/.openclaw/workspace/harvest/tests/` and `…/scripts/` |

## What this proposal delivers (cumulative through Stage 2.3)

```
work/proposed/harvest-build/
├── README.md                           # this file
├── pyproject.toml                      # HARVEST package manifest (deps for ALL stages)
├── .env.example                        # YOUTUBE_API_KEY + HARVEST_DB_DSN template
│
├── embeddings/                         # Stage 2.2b ✅ verified
│   ├── __init__.py
│   └── polyllm_client.py               # in-process PolyLLM wrapper, embed_sync helper
│
├── db/                                 # Stage 2.3 (new this update)
│   ├── __init__.py
│   ├── connection.py                   # psycopg + pgvector, single conn per `with` block
│   └── queries.py                      # SQL helpers (idempotent inserts, snapshot writers)
│
├── fetchers/                           # Stage 2.3 (new this update)
│   ├── __init__.py
│   ├── scrapetube_client.py            # discovery — handles renderer title/thumb shapes
│   ├── youtube_data_api.py             # batch stats enrichment + ISO 8601 duration parser
│   └── yt_dlp_fallback.py              # subprocess wrapper for the fallback path
│
├── pollers/                            # Stage 2.3
│   ├── __init__.py
│   ├── channel_poll.py                 # main poll loop (the cron entry point)
│   └── seed.py                         # add_channel + bulk seed CLI (reused by Stage 2.4 MCP tool)
│
├── tools.py                            # Stage 2.4 — 6 tool implementations
├── server.py                           # Stage 2.4 — FastMCP wiring
│
├── SKILL.md                            # Stage 2.5 (new this update) — install destination: ~/.openclaw/skills/harvest/SKILL.md
│
├── tests/                              # 7 + 16 + 8 + 15 = 46 tests
│   ├── conftest.py                     # sys.path setup for harvest-build + polyllm
│   ├── test_polyllm_client.py          # 7 — Stage 2.2b
│   ├── test_fetchers.py                # 16 — Stage 2.3
│   ├── test_pollers.py                 #  8 — Stage 2.3
│   └── test_tools.py                   # 15 — Stage 2.4 (new this update)
│
└── scripts/
    ├── smoke_embeddings.py             # ✅ verified — 768-dim from PolyLLM
    ├── smoke_fetchers.py               # ✅ verified live against @MrBeast (484M subs, 3 shorts)
    ├── smoke_poll.py                   # needs DB (Stage 2.1 setup deferred per your call)
    └── CRON_INSTALL.md                 # PROPOSAL-ONLY cron install checklist
```

## Design choices (what's worth scrutinizing)

### Why in-process import, not subprocess or HTTP

PolyLLM is stdio-MCP only — there's no HTTP transport to call. The
options were (a) spawn `polyllm` as a subprocess and talk MCP over
stdio (≥50 ms IPC overhead per call, complex error handling), or
(b) import PolyLLM as a Python package directly. We chose (b) — same
process, zero IPC, PolyLLM's hot-reload + key rotation keep working,
and **HARVEST never touches a key file**.

### Why we rebuild the runtime locally instead of `from server import PolyLLM`

PolyLLM's `server.py` lives at the project root (`~/Agent_Generator/mcp/polyllm/server.py`),
not inside the `polyllm` package. Importing it would require either
sys.path manipulation or a wheel install of `server.py`, both of which
tie HARVEST to PolyLLM's filesystem layout.

Instead, `embeddings/polyllm_client.py` imports only the public
package surface (`polyllm.router.Router`, `polyllm.pool.Pool`,
`polyllm.config.load_*`, the adapters) and re-implements the ~15 lines
of `server.build_runtime()`. The duplication is bounded; the API
surface is clean. Future siblings (caretaker_knowledge_graph,
fanout_batcher, etc.) can copy this same shim.

### Singletons + a thread-safe lazy build

Module-level `_router` is built lazily on first `embed()` call,
double-checked under a `threading.Lock` so multiple threads at first
import don't construct two runtimes. After build, the watcher is
started so `keys.yaml` / `providers.yaml` / `tiers.yaml` hot-reload
keeps working in HARVEST's process.

### Always pass `output_dimensionality=768`

`gemini-embedding-001` defaults to 3072-dim. HARVEST's pgvector
columns are `vector(768)`. The wrapper always passes
`output_dimensionality=768`, and **also defensively checks the
returned `dim`** — if PolyLLM ever returns something other than 768
(e.g. someone deletes the kwarg), HARVEST raises rather than write
garbage into the column.

### Sync wrapper for the poller

The poller (Stage 2.3) is sync — it processes one channel at a time
and blocks on DB writes. `embed_sync(text)` is a one-line wrapper
around `asyncio.run(embed(text))` so the poller doesn't need to grow
an event loop.

## How to test (after batch install)

```bash
# 1. Install PolyLLM in HARVEST's venv (from harvest-build/ directory).
python -m venv .venv
.venv/bin/pip install -e /Users/andydominguez/Agent_Generator/mcp/polyllm
.venv/bin/pip install -e ".[dev]"

# 2. Run unit tests (no network, all stubbed).
.venv/bin/pytest tests/ -v
# Expected: 7 passed

# 3. Run live smoke (hits PolyLLM → Gemini, ~0 quota).
.venv/bin/python scripts/smoke_embeddings.py
# Expected:
#   text:           'the quick brown fox jumps over the lazy dog'
#   dim:            768
#   first 4 floats: [-0.0136..., 0.0107..., -0.0008..., -0.0484...]
#   OK
```

## Open questions for Andy

| # | Question | My recommendation |
|---|---|---|
| 1 | The wrapper imports polyllm via the package path and rebuilds the runtime locally. Acceptable, or do you prefer a server.py-style import (sys.path hack) or a refactor of polyllm to expose `build_runtime()` as a public API? | Acceptable as-is. The shim is 15 lines; refactoring polyllm is a separate proposal. |
| 2 | Should `embed_sync` be retained, or do you want HARVEST's poller to grow an event loop and call `embed` directly? | Retain. Sync wrapper is simpler for the poller and zero overhead. |
| 3 | Should we also add `embed_batch(texts: list[str]) -> list[list[float]]`? PolyLLM doesn't have `llm_batch_embed` yet, so this would just be a `gather()` of N parallel `embed()` calls. | Defer. HARVEST's poll-rate is ~300 embeds/poll which is fine sequential at <1s each. Add when needed. |

## Pairs with: PolyLLM stage 2.2a (prerequisite — already applied), HARVEST schema vector(768) columns, HARVEST poller stage 2.3 (will use embed_sync)

## Verification status

### Stage 2.2b (verified 2026-05-10)
- [x] `pytest tests/test_polyllm_client.py -v` → **7 passed**
- [x] `python scripts/smoke_embeddings.py` → `dim: 768`, OK

### Stage 2.3 (verified 2026-05-10)
- [x] `pytest tests/test_fetchers.py tests/test_pollers.py -v` → **24 passed**
- [x] `python scripts/smoke_fetchers.py` against `@MrBeast` → resolved channel (484M subs, 121B total views), scrapetube returned 3 shorts, Data API batch-enriched stats (101M / 110M / 9M views), 768-dim embedding of description
- [ ] `python scripts/smoke_poll.py` — needs DB (Stage 2.1's setup.sh deferred per your call)

### Stage 2.4 (verified 2026-05-10)
- [x] `pytest tests/test_tools.py -v` → **15 passed**
- [x] `python -c "import server; ..."` → **6 MCP tools registered cleanly:** harvest_add_channel, harvest_channel_detail, harvest_log_clip_performance, harvest_recent_uploads, harvest_similar_channels, harvest_trends

### Live smoke finding (Stage 2.3, fixed in Stage 2.4 update)

scrapetube's title extractor returned empty strings for **shorts** because
shorts use `reelWatchEndpoint` (different shape than `videoRenderer`).
The poller's `s.get("title") or v["title"]` falls back to Data API's
snippet.title (always populated), so production behavior is correct —
but I updated `_extract_title` to also try the `accessibilityData.label`
path so scrapetube-only mode (no Data API) still gets titles. Long-form
videos were never affected.

### Stage 2.3 design choices worth scrutinizing

- **scrapetube + Data API split** matches the recon brief's Architecture
  adjustment 1: scrapetube does discovery (returns `videoRenderer` dicts
  with UI strings), then `youtube_data_api.get_videos_batch` batch-enriches
  up to 50 videos per call for clean numeric stats. ~5 quota units per poll
  cycle for 50 channels.

- **yt-dlp is the fallback for both halves.** When scrapetube returns 0
  videos (HTML drift / channel banned scrapers / etc.) we try
  `yt-dlp --flat-playlist`. When Data API quota is exhausted we set a
  `data_api_disabled` flag and skip enrichment for the rest of the poll
  rather than per-video yt-dlp calls (too slow at scale). Per-video
  yt-dlp metadata is still available for ad-hoc use.

- **Embed only NEW videos' titles.** `get_existing_video_ids(channel_id)`
  is the dedup gate. Re-polling a channel does NOT re-embed already-known
  titles — saves quota and keeps embeddings stable.

- **Snapshots are append-only and bulk-inserted.** `executemany` writes
  all `video_snapshots` rows for the channel in one call. `channel_snapshots`
  gets one row per channel per poll. Both are pure inserts — no UPDATE.

- **Per-channel commits + rollback.** Each channel poll runs in its own
  implicit transaction; `c.commit()` on success, `c.rollback()` on
  exception. One bad channel doesn't poison the rest of the cycle.

- **`embed_sync` not `await embed`.** The poller is sync end-to-end —
  no event loop, no `asyncio.run` per call. This matches the design
  decision Andy approved in Stage 2.2b.

### What's NOT in this stage

- The 6 MCP tools (Stage 2.4)
- The 50-channel seed proposal at `work/proposed/harvest-seed-channels.md` (Stage 3)
- The cron install itself (the `scripts/CRON_INSTALL.md` is propose-only)
- A 2-account Postgres pool (single connection per `with` block is enough for sequential polling)

## Stage 2.4 design choices to scrutinize

- **Tools split into `tools.py` + `server.py`.** Each tool function takes a
  psycopg connection plus its args and returns JSON-serializable data.
  `server.py` is just FastMCP wiring — opens a `with conn() as c:` block
  per call and delegates to `tools.<func>`. This keeps tools.py testable
  without FastMCP and lets future siblings (CLIPPER's own MCP, etc.) call
  the same functions in-process.

- **Read tools open fresh connections, no commit.** `harvest_trends`,
  `_recent_uploads`, `_similar_channels`, `_channel_detail`. Single
  cursor, return rows.

- **Write tools commit inside the tool function.** `harvest_add_channel`
  delegates to `pollers.seed.add_channel` (already commits).
  `harvest_log_clip_performance` commits twice — once after the insert,
  once after `REFRESH MATERIALIZED VIEW CONCURRENTLY channel_score`
  (CONCURRENTLY requires no open transaction).

- **Niche filter.** `harvest_trends(niche="cooking", ...)` embeds the
  niche string via PolyLLM and adds a `<=>` cosine-distance filter
  + `niche_similarity` column. Threshold is `1 - distance > 0.5`
  (cosine similarity > 0.5). Adjustable later.

- **`harvest_add_channel` strips URL prefixes.** Accepts handles,
  channel IDs, or full youtube.com URLs. Trailing slashes also stripped.

- **`render_status` is a CHECK constraint at the schema level AND a
  Python guard at the tool level.** Belt-and-suspenders — invalid
  status fails fast at the API surface before hitting the DB.

## Open questions (Stage 2.4)

| # | Question | My recommendation |
|---|---|---|
| 1 | Niche similarity threshold of `0.5` for `harvest_trends(niche=…)` — too loose, too tight, or fine? | Fine for v1 — easy to tune later by adjusting one constant. |
| 2 | `harvest_recent_uploads` LIMIT 100 hard-coded. Add a `limit` param? | Defer. CLIPPER will rarely want more than 100 candidates per call; if it does, add the param then. |
| 3 | Should `harvest_log_clip_performance` skip the materialized-view refresh on every call (could be expensive at scale)? | Refresh is fine at v1 scale (≤5K channels). If write throughput grows, batch via a periodic cron. |

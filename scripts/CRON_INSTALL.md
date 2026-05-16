# HARVEST cron install — PROPOSAL ONLY

**Do NOT run anything in this file automatically.** This is a manual
checklist for Andy. Per the build prompt: *"Propose, don't apply for any
cron install or system-level changes."*

## Prerequisites (must be done first)

- [ ] Stage 2.1 `setup.sh` has been run — `psql -d harvest -c "\dt"` shows 5 tables
- [ ] `YOUTUBE_API_KEY` is set in `.env` and verified by `python scripts/smoke_fetchers.py`
- [ ] HARVEST workspace has been moved to its final home (e.g. `~/.openclaw/workspace/harvest/`)
- [ ] PolyLLM is running and `python scripts/smoke_embeddings.py` succeeds
- [ ] At least one channel is seeded (`python -m pollers.seed @MrBeast`) — otherwise the poll is a no-op

## The cron line

Per the build prompt: every 6 hours, with `caffeinate -i` so the Mac
doesn't sleep through it. Substitute the actual install path for
`<HARVEST_ROOT>` and the venv's python interpreter for `<PYTHON>`:

```cron
# HARVEST poll — every 6 hours, prevents sleep, logs to logs/poll-YYYY-MM-DD.log
0 */6 * * * /usr/bin/caffeinate -i <PYTHON> -m pollers.channel_poll >> <HARVEST_ROOT>/logs/cron.out 2>&1
```

For Andy's likely install at `~/.openclaw/workspace/harvest/` with a venv at `.venv/`:

```cron
0 */6 * * * /usr/bin/caffeinate -i /Users/andydominguez/.openclaw/workspace/harvest/.venv/bin/python -m pollers.channel_poll >> /Users/andydominguez/.openclaw/workspace/harvest/logs/cron.out 2>&1
```

## How to install (manual — do NOT script this)

```bash
# 1. View current crontab
crontab -l

# 2. Edit (opens $EDITOR)
crontab -e

# 3. Append the line above (with paths substituted), save, exit

# 4. Verify
crontab -l | grep HARVEST
```

## How to verify it ran

```bash
# Watch the next scheduled tick (or wait for cron)
tail -f ~/.openclaw/workspace/harvest/logs/cron.out

# After it fires, check the structured log
tail -50 ~/.openclaw/workspace/harvest/logs/poll-$(date +%Y-%m-%d).log

# Confirm channels were polled
psql -d harvest -c "SELECT channel_id, last_polled_at FROM channels ORDER BY last_polled_at DESC LIMIT 5;"

# Confirm snapshots were written
psql -d harvest -c "SELECT COUNT(*) AS new_snapshots FROM video_snapshots WHERE snapshot_at > NOW() - INTERVAL '1 hour';"
```

## How to test BEFORE installing the cron

Run the poll loop manually first, observe the log output, confirm DB rows landed:

```bash
cd ~/.openclaw/workspace/harvest    # (or wherever HARVEST is installed)
source .venv/bin/activate
python -m pollers.channel_poll
```

Expected: ~30-60 seconds for 5 channels, ~10 minutes for 50 channels.
Logs to `logs/poll-YYYY-MM-DD.log` with one line per channel.

## How to remove the cron

```bash
crontab -e
# Delete the HARVEST line, save, exit
```

## Why caffeinate

macOS aggressively sleeps when on battery / lid closed / idle. `caffeinate -i`
keeps the system awake just for the duration of the command. Without it,
cron jobs scheduled while the Mac is asleep will be skipped (NOT deferred —
silently skipped). Andy has confirmed this is the existing pattern across
his other cron jobs.

## Edge cases worth flagging in the cron line

- **Overlapping runs.** If a poll runs longer than 6 hours (it shouldn't —
  ours target ~10 minutes for 50 channels), two pollers could overlap. To
  guard, prepend `flock -n /tmp/harvest-poll.lock` to the cron command.
  Skip for v1; revisit if poll duration creeps up.
- **Quota reset on UTC midnight.** Data API quota resets at midnight UTC.
  The 6-hour cadence (00:00, 06:00, 12:00, 18:00 local) means one poll
  cycle straddles the reset only if Andy is in a UTC offset that aligns
  awkwardly. Not a problem at our 1% quota usage.
- **Long-running smoke + cron firing simultaneously.** Cron will start
  another `pollers.channel_poll` even if Andy is in the middle of running
  smoke_poll.py. Both write to the same DB. With ON CONFLICT clauses on
  the writes, the worst case is duplicate snapshots in the same minute —
  acceptable.

## Open questions

| # | Question | Recommendation |
|---|---|---|
| 1 | 6-hour cadence as spec, or different? | 6h. Spec'd, gives time-windowed velocity at meaningful resolution. |
| 2 | Add `flock` guard against overlapping runs from day 1? | Defer. Polls are short; revisit if duration grows. |
| 3 | Want a separate cron for periodic `REFRESH MATERIALIZED VIEW channel_score`? | Defer. Stage 2.4 will refresh inside `harvest_log_clip_performance`; daily refresh is an option if CLIPPER stops calling. |

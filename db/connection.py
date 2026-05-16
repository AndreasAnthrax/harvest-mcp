"""Postgres connection helper. Single connection per `with conn() as c:` block.

The poller is sequential (one channel at a time, blocking on DB writes).
A pool is overkill for v1; revisit if we ever parallelize the poll loop.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

# .env is optional; if python-dotenv is installed and .env exists, load it.
try:
    from dotenv import load_dotenv

    _env_path = Path(__file__).resolve().parent.parent / ".env"
    if _env_path.exists():
        load_dotenv(_env_path)
except ImportError:
    pass

# macOS Homebrew Postgres puts its Unix socket in /tmp. psycopg3 won't
# accept the bare `postgresql:///harvest` (empty host trips IDNA encoding),
# so we explicitly set host=/tmp. Override via HARVEST_DB_DSN if your
# socket lives elsewhere (Linux is typically /var/run/postgresql).
DSN = os.environ.get("HARVEST_DB_DSN", "postgresql:///harvest?host=/tmp")


@contextmanager
def conn():
    """Yield a psycopg connection with pgvector adapter registered and
    dict_row factory. Caller manages transactions via `with c.transaction():`
    or by relying on autocommit (off by default — call c.commit() yourself)."""
    with psycopg.connect(DSN, row_factory=dict_row) as c:
        # pgvector type adapter — required for inserting/selecting vector(N) columns
        # via Python lists. Imported lazily so unit tests that mock psycopg work.
        from pgvector.psycopg import register_vector

        register_vector(c)
        yield c

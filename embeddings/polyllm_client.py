"""HARVEST embedding client — thin wrapper over PolyLLM's Router.

Why in-process import (not subprocess, not HTTP):
- PolyLLM is stdio-MCP only; no HTTP transport exists.
- Subprocess IPC adds ~50 ms per call and complicates error handling.
- Direct import keeps PolyLLM's hot-reload + key rotation working — keys
  live in PolyLLM's keys.yaml, never in HARVEST's env or workspace.

Why we rebuild the runtime locally instead of importing server.PolyLLM:
- server.py lives at PolyLLM's project root, not inside the polyllm
  package. Importing it would require sys.path manipulation, which
  ties HARVEST to PolyLLM's filesystem layout. Re-using only the
  package-public API (Router, Pool, adapters, config loaders) is
  cleaner and matches how a future caretaker_knowledge_graph or other
  sibling MCP would consume PolyLLM.

Setup: PolyLLM must be installed in HARVEST's venv:
    pip install -e /Users/andydominguez/Agent_Generator/mcp/polyllm
"""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path
from typing import Any

from polyllm.adapters.base import OpenAICompatAdapter
from polyllm.adapters.gemini import GeminiAdapter
from polyllm.config import is_placeholder, load_keys, load_providers, load_tiers
from polyllm.errors import NoAvailableProviderError
from polyllm.log import CallLog
from polyllm.pool import Pool
from polyllm.reload import ConfigWatcher
from polyllm.router import Router

POLYLLM_ROOT = Path(os.environ.get(
    "POLYLLM_ROOT",
    "/Users/andydominguez/Agent_Generator/mcp/polyllm",
))

EMBED_DIM = 768  # HARVEST schema: vector(768). Always pass to PolyLLM.

# Module-level singletons. Built lazily on first call.
_router: Router | None = None
_watcher: ConfigWatcher | None = None
_build_lock = threading.Lock()


def _build_router() -> tuple[Router, ConfigWatcher]:
    """Construct a Router exactly the way server.PolyLLM does, but
    without importing server.py. Mirrors server.build_runtime()."""
    if not POLYLLM_ROOT.exists():
        raise RuntimeError(
            f"POLYLLM_ROOT does not exist: {POLYLLM_ROOT}. "
            f"Set the POLYLLM_ROOT env var or install polyllm at the default path."
        )
    providers = load_providers(POLYLLM_ROOT / "providers.yaml")
    tiers = load_tiers(POLYLLM_ROOT / "tiers.yaml")
    keys = load_keys(POLYLLM_ROOT / "keys.yaml")
    pool = Pool()
    pool.install_providers(providers.providers)
    pool.install_keys([k for k in keys.keys if not is_placeholder(k.secret)])
    adapters: dict[str, Any] = {}
    for p in providers.providers:
        if p.adapter == "openai_compat":
            auth = "bearer" if p.auth == "bearer" else "none"
            adapters[p.id] = OpenAICompatAdapter(p.base_url, auth_style=auth)
        elif p.adapter == "gemini_native":
            adapters[p.id] = GeminiAdapter(p.base_url)
    call_log = CallLog(POLYLLM_ROOT / "logs")
    router = Router(pool, providers, tiers, adapters, call_log)
    watcher = ConfigWatcher(POLYLLM_ROOT, pool, router)
    return router, watcher


def _get_router() -> Router:
    """Return the singleton Router, building it on first call."""
    global _router, _watcher
    if _router is None:
        with _build_lock:
            if _router is None:  # double-checked
                _router, _watcher = _build_router()
                _watcher.start()
    return _router


async def embed(text: str) -> list[float]:
    """Return a 768-dim Gemini embedding vector for `text`.

    Raises:
        ValueError: if `text` is empty or whitespace-only.
        RuntimeError: if PolyLLM has no available embed provider, or
                      if the returned vector is not 768-dimensional
                      (defensive — pgvector columns are vector(768)).
    """
    if not text or not text.strip():
        raise ValueError("embed: text must be non-empty")
    router = _get_router()
    try:
        result = await router.embed(
            text,
            tier="embed",
            caller="harvest",
            output_dimensionality=EMBED_DIM,
        )
    except NoAvailableProviderError as e:
        raise RuntimeError(f"polyllm embed failed: {e}") from e
    dim = result["dim"]
    if dim != EMBED_DIM:
        raise RuntimeError(
            f"polyllm returned dim={dim}, expected {EMBED_DIM}. "
            f"Check PolyLLM tiers.yaml and providers.yaml for the embed tier."
        )
    return result["vector"]


def embed_sync(text: str) -> list[float]:
    """Synchronous convenience wrapper for callers outside an event loop
    (the channel poller is sync — sees one channel at a time)."""
    return asyncio.run(embed(text))


def shutdown() -> None:
    """Stop the config watcher. Optional — process exit handles it.
    Useful in tests and for clean shutdown in long-lived processes."""
    global _router, _watcher
    if _watcher is not None:
        _watcher.stop()
    _watcher = None
    _router = None

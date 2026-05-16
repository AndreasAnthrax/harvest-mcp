"""Unit tests for harvest.embeddings.polyllm_client.

All tests stub the underlying Router so no network or live PolyLLM is
required. The live end-to-end check lives in scripts/smoke_embeddings.py.
"""

from __future__ import annotations

from typing import Any

import pytest

from embeddings import polyllm_client as pc


@pytest.fixture(autouse=True)
def _reset_singleton(monkeypatch):
    """Each test starts with a fresh module-level singleton."""
    pc._router = None
    pc._watcher = None
    yield
    pc._router = None
    pc._watcher = None


class FakeRouter:
    """Minimal stand-in for polyllm.router.Router."""

    def __init__(self, *, dim: int = 768, raise_exc: Exception | None = None) -> None:
        self.dim = dim
        self.raise_exc = raise_exc
        self.calls: list[dict[str, Any]] = []

    async def embed(self, text, *, tier=None, caller=None, output_dimensionality=None, **kw):
        self.calls.append({
            "text": text, "tier": tier, "caller": caller,
            "output_dimensionality": output_dimensionality, "kw": kw,
        })
        if self.raise_exc:
            raise self.raise_exc
        return {
            "vector": [0.5] * self.dim,
            "dim": self.dim,
            "model_used": "gemini-embedding-001",
            "provider_used": "gemini",
            "account_used": "acct-1",
            "key_id": "gem-1",
            "tokens_in": 0,
            "latency_ms": 42,
            "mode": "loose",
        }


def _install_router(fake: FakeRouter, monkeypatch):
    """Bypass _build_router and inject the fake."""
    monkeypatch.setattr(pc, "_router", fake)
    # Fake a watcher that no-ops on stop()
    monkeypatch.setattr(pc, "_watcher", type("W", (), {"stop": lambda self: None})())


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_embed_happy_path_returns_768_floats(monkeypatch):
    fake = FakeRouter(dim=768)
    _install_router(fake, monkeypatch)

    vec = await pc.embed("hello world")

    assert len(vec) == 768
    assert all(isinstance(v, float) for v in vec)
    # Caller plumbing
    assert len(fake.calls) == 1
    assert fake.calls[0]["text"] == "hello world"
    assert fake.calls[0]["tier"] == "embed"
    assert fake.calls[0]["caller"] == "harvest"
    assert fake.calls[0]["output_dimensionality"] == 768


# ---------------------------------------------------------------------------
# Defensive guards
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_embed_empty_text_raises_value_error(monkeypatch):
    _install_router(FakeRouter(), monkeypatch)
    with pytest.raises(ValueError, match="non-empty"):
        await pc.embed("")
    with pytest.raises(ValueError, match="non-empty"):
        await pc.embed("   ")


@pytest.mark.asyncio
async def test_embed_wrong_dim_raises_runtime_error(monkeypatch):
    """If PolyLLM ever returns a non-768 vector (e.g. someone forgot
    output_dimensionality in tiers.yaml), HARVEST should refuse it
    rather than write garbage into a vector(768) column."""
    _install_router(FakeRouter(dim=3072), monkeypatch)
    with pytest.raises(RuntimeError, match="dim=3072, expected 768"):
        await pc.embed("hi")


@pytest.mark.asyncio
async def test_embed_propagates_no_available_provider(monkeypatch):
    """PolyLLM raises NoAvailableProviderError when all keys/providers
    are exhausted. HARVEST translates that into a RuntimeError so the
    poller can decide to retry next cycle vs. abort."""
    from polyllm.errors import NoAvailableProviderError
    fake = FakeRouter(raise_exc=NoAvailableProviderError(
        message="all gemini accounts cooling", diagnostics={},
    ))
    _install_router(fake, monkeypatch)

    with pytest.raises(RuntimeError, match="polyllm embed failed"):
        await pc.embed("hi")


# ---------------------------------------------------------------------------
# Singleton behavior
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_router_built_only_once(monkeypatch):
    """Calling embed() twice should not rebuild the router. We verify
    by counting how many times _build_router is invoked."""
    build_count = 0

    def fake_build():
        nonlocal build_count
        build_count += 1
        fake_router = FakeRouter()
        fake_watcher = type("W", (), {"start": lambda self: None, "stop": lambda self: None})()
        return fake_router, fake_watcher

    monkeypatch.setattr(pc, "_build_router", fake_build)
    pc._router = None  # force lazy build path

    await pc.embed("first")
    await pc.embed("second")
    await pc.embed("third")

    assert build_count == 1


# ---------------------------------------------------------------------------
# Sync wrapper
# ---------------------------------------------------------------------------

def test_embed_sync_returns_vector(monkeypatch):
    """The poller is sync (sees one channel at a time, blocks on DB
    writes between calls) — embed_sync wraps the async call for it."""
    _install_router(FakeRouter(), monkeypatch)
    vec = pc.embed_sync("hi")
    assert len(vec) == 768


# ---------------------------------------------------------------------------
# EMBED_DIM exposed
# ---------------------------------------------------------------------------

def test_embed_dim_constant_exposed():
    """The schema cares about this constant — ensure it stays at 768."""
    assert pc.EMBED_DIM == 768

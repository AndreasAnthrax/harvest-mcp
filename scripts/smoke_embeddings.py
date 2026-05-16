"""Manual smoke for HARVEST's embedding wrapper. Hits live PolyLLM →
live Gemini. Run AFTER pip-installing polyllm in HARVEST's venv:

    cd ~/Documents/Claude/Projects/CLAUDE_TO_JARVIS/work/proposed/harvest-build
    python scripts/smoke_embeddings.py

Costs ~0 quota. Should complete in <2s. Prints provider, model, dim,
first 4 floats. Same shape as PolyLLM's smoke_embed.py but verifies
HARVEST's wrapper specifically.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# Add harvest-build root + PolyLLM root to sys.path. Mirrors tests/conftest.py.
# Once HARVEST is properly pip-installed alongside polyllm, both lines no-op.
import os
HERE = Path(__file__).resolve().parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
POLYLLM_ROOT = Path(os.environ.get(
    "POLYLLM_ROOT",
    "/Users/andydominguez/Agent_Generator/mcp/polyllm",
))
if str(POLYLLM_ROOT) not in sys.path:
    sys.path.insert(0, str(POLYLLM_ROOT))

from embeddings import EMBED_DIM, embed, shutdown


async def _amain() -> int:
    text = "the quick brown fox jumps over the lazy dog"
    vec = await embed(text)
    if len(vec) != EMBED_DIM:
        print(f"WRONG DIM: got {len(vec)}, expected {EMBED_DIM}", file=sys.stderr)
        return 1
    print(f"text:           {text!r}")
    print(f"dim:            {len(vec)}")
    print(f"first 4 floats: {vec[:4]}")
    print("OK")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(_amain()))
    finally:
        shutdown()

"""pytest config — adds harvest-build root + PolyLLM root to sys.path
so tests can `from embeddings...` and `from polyllm...` without a
wheel install. Mirrors PolyLLM's own conftest pattern."""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

POLYLLM_ROOT = Path(os.environ.get(
    "POLYLLM_ROOT",
    "/Users/andydominguez/Agent_Generator/mcp/polyllm",
))
if str(POLYLLM_ROOT) not in sys.path:
    sys.path.insert(0, str(POLYLLM_ROOT))

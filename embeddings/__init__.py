"""HARVEST embeddings — single module, single function: embed(text)."""

from .polyllm_client import EMBED_DIM, embed, embed_sync, shutdown

__all__ = ["embed", "embed_sync", "shutdown", "EMBED_DIM"]

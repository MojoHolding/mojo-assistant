"""
rag/embedder.py
Wraps SentenceTransformer so it's loaded once and reused across requests.
Swap the model name in config.py to upgrade embeddings without touching other code.
"""
from functools import lru_cache
from sentence_transformers import SentenceTransformer
from config import settings


@lru_cache(maxsize=1)
def get_embedder() -> SentenceTransformer:
    """Load the embedding model once; cached for the lifetime of the process."""
    return SentenceTransformer(settings.embedding_model)


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed a list of strings → list of float vectors."""
    model = get_embedder()
    return model.encode(texts, show_progress_bar=False).tolist()


def embed_query(query: str) -> list[float]:
    """Embed a single query string."""
    return embed_texts([query])[0]

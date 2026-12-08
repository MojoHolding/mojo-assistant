"""
rag/vector_store.py
Thin wrapper around ChromaDB holding the synced Freshdesk tickets.

Use `get_store()` rather than constructing VectorStore directly: it keeps a
single client (and therefore a single loaded embedding model) per process
instead of one per importing module.
"""
import chromadb
from chromadb.config import Settings as ChromaSettings
from config import settings
from rag.embedder import embed_texts, embed_query


class VectorStore:
    """Persistent ChromaDB client with MOJO collections."""

    def __init__(self):
        self.client = chromadb.PersistentClient(
            path=settings.chroma_persist_dir,
            settings=ChromaSettings(anonymized_telemetry=False),
        )

    def _get_or_create(self, name: str):
        return self.client.get_or_create_collection(
            name=name,
            metadata={"hnsw:space": "cosine"},   # cosine similarity
        )

    def upsert(
        self,
        collection_name: str,
        documents: list[str],
        ids: list[str],
        metadatas: list[dict] | None = None,
    ) -> None:
        """Add or update documents in a collection."""
        collection = self._get_or_create(collection_name)
        embeddings = embed_texts(documents)
        collection.upsert(
            ids=ids,
            documents=documents,
            embeddings=embeddings,
            metadatas=metadatas or [{} for _ in documents],
        )

    def query(
        self,
        collection_name: str,
        query_text: str,
        n_results: int | None = None,
        where: dict | None = None,
    ) -> list[dict]:
        """
        Semantic search. Returns list of dicts:
            {"id": ..., "document": ..., "metadata": ..., "distance": ...}
        """
        collection = self._get_or_create(collection_name)
        k = n_results or settings.retrieval_top_k
        q_embedding = embed_query(query_text)

        kwargs = dict(
            query_embeddings=[q_embedding],
            n_results=min(k, collection.count() or 1),
            include=["documents", "metadatas", "distances"],
        )
        if where:
            kwargs["where"] = where

        result = collection.query(**kwargs)

        hits = []
        for doc, meta, dist, doc_id in zip(
            result["documents"][0],
            result["metadatas"][0],
            result["distances"][0],
            result["ids"][0],
        ):
            hits.append({
                "id": doc_id,
                "document": doc,
                "metadata": meta,
                "distance": round(dist, 4),
                "score": round(1 - dist, 4),  # cosine similarity 0→1
            })
        return hits

    def delete(self, collection_name: str, ids: list[str]) -> None:
        """Remove documents by id (e.g. the demo seed tickets once real ones are synced)."""
        if ids:
            self._get_or_create(collection_name).delete(ids=ids)

    def tag_missing(self, collection_name: str, key: str, value, id_prefix: str = "") -> int:
        """Set metadata `key`=`value` on documents (optionally only ids starting with
        `id_prefix`) that don't have `key` yet. No re-embedding. Returns how many changed."""
        col = self._get_or_create(collection_name)
        got = col.get(include=["metadatas"])
        ids, metas = [], []
        for doc_id, meta in zip(got["ids"], got["metadatas"]):
            meta = meta or {}
            if doc_id.startswith(id_prefix) and key not in meta:
                ids.append(doc_id)
                metas.append({**meta, key: value})
        for i in range(0, len(ids), 500):
            col.update(ids=ids[i:i + 500], metadatas=metas[i:i + 500])
        return len(ids)

    def ids(self, collection_name: str) -> list[str]:
        return self._get_or_create(collection_name).get(include=[])["ids"]

    def count(self, collection_name: str) -> int:
        return self._get_or_create(collection_name).count()


_store: "VectorStore | None" = None


def get_store() -> VectorStore:
    """Return the process-wide VectorStore, creating it on first use."""
    global _store
    if _store is None:
        _store = VectorStore()
    return _store

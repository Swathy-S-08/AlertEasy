"""ChromaDB vector store for CAP disaster alerts."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import chromadb

from src.alerts import DEFAULT_ALERTS_DIR, format_alert_document, load_alerts

EmbeddingFn = Callable[[List[str]], List[List[float]]]


def chunk_text(text: str, chunk_size: int = 400, overlap: int = 60) -> List[str]:
    """Split `text` into overlapping character windows."""
    if overlap >= chunk_size:
        raise ValueError("overlap must be smaller than chunk_size")
    chunks: List[str] = []
    step = chunk_size - overlap
    for start in range(0, len(text), step):
        piece = text[start : start + chunk_size].strip()
        if piece:
            chunks.append(piece)
    return chunks


def _default_embedder(model_name: str = "all-MiniLM-L6-v2") -> EmbeddingFn:
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(model_name)

    def embed(texts: List[str]) -> List[List[float]]:
        return model.encode(texts, normalize_embeddings=True).tolist()

    return embed


class AlertVectorStore:
    """Persistent or in-memory Chroma vector store over disaster alert documents."""

    def __init__(
        self,
        persist_directory: Optional[str] = None,
        collection_name: str = "disaster_alerts",
        embedding_fn: Optional[EmbeddingFn] = None,
    ) -> None:
        self._embed: Optional[EmbeddingFn] = embedding_fn
        self._client = (
            chromadb.PersistentClient(path=persist_directory)
            if persist_directory
            else chromadb.EphemeralClient()
        )
        self._collection = self._client.get_or_create_collection(
            name=collection_name,
            metadata={"hnsw:space": "cosine"},
        )

    def _get_embedder(self) -> EmbeddingFn:
        if self._embed is None:
            self._embed = _default_embedder()
        return self._embed

    def count(self) -> int:
        return self._collection.count()

    def add_doc(
        self,
        doc_id: str,
        text: str,
        metadata: Optional[Dict[str, str]] = None,
    ) -> None:
        embedding = self._get_embedder()([text])[0]
        self._collection.upsert(
            ids=[doc_id],
            documents=[text],
            embeddings=[embedding],
            metadatas=[metadata or {}],
        )

    def load_alerts_dir(
        self,
        alerts_dir: str | Path = DEFAULT_ALERTS_DIR,
        chunk_size: int = 800,
        overlap: int = 100,
    ) -> int:
        """Index all CAP XML alert files from `alerts_dir` into the collection."""
        alerts = load_alerts(alerts_dir)
        ids: List[str] = []
        docs: List[str] = []
        metas: List[Dict[str, str]] = []

        for alert in alerts:
            full_doc = format_alert_document(alert)
            chunks = chunk_text(full_doc, chunk_size=chunk_size, overlap=overlap)
            for idx, chunk in enumerate(chunks):
                ids.append(f"{alert.identifier}__{idx}")
                docs.append(chunk)
                metas.append(
                    {
                        "identifier": alert.identifier,
                        "disaster_type": alert.disaster_type,
                        "severity": alert.severity,
                        "source_file": alert.source_file,
                    }
                )

        if ids:
            embeddings = self._get_embedder()(docs)
            self._collection.upsert(
                ids=ids,
                documents=docs,
                embeddings=embeddings,
                metadatas=metas,
            )
        return len(ids)

    def search_scored(self, query: str, top_k: int = 3) -> List[Tuple[str, float, str]]:
        """Return `(document_text, similarity_score, doc_id)` tuples ordered by similarity."""
        if self._collection.count() == 0:
            return []
        query_emb = self._get_embedder()([query])[0]
        n = min(top_k, self._collection.count())
        result = self._collection.query(
            query_embeddings=[query_emb],
            n_results=n,
            include=["documents", "distances"],
        )
        docs = (result.get("documents") or [[]])[0]
        distances = (result.get("distances") or [[]])[0]
        ids = (result.get("ids") or [[]])[0]
        return [
            (doc, max(0.0, 1.0 - float(dist)), doc_id)
            for doc, dist, doc_id in zip(docs, distances, ids)
        ]

    def search_texts(self, query: str, top_k: int = 3) -> List[str]:
        return [text for text, _score, _doc_id in self.search_scored(query, top_k)]

    def search_with_ids(self, query: str, top_k: int = 3) -> List[Tuple[str, str]]:
        return [(text, doc_id) for text, _score, doc_id in self.search_scored(query, top_k)]

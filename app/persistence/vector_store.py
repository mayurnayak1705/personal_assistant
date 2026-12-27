"""pgvector-backed semantic memory store in its own PostgreSQL database."""

from __future__ import annotations

from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.core.debug import postgres_connection
from app.core.database import vector_postgres_config


def get_vector_connection():
    return postgres_connection(vector_postgres_config(), row_factory=dict_row)


def _literal(values: list[float]) -> str:
    if not values:
        raise ValueError("An embedding cannot be empty.")
    return "[" + ",".join(format(float(value), ".9g") for value in values) + "]"


def init_vector_schema() -> None:
    """Install pgvector and create the semantic memory vector table."""
    with get_vector_connection() as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS memory_embeddings (
                memory_id TEXT PRIMARY KEY,
                summary TEXT NOT NULL,
                metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
                embedding vector NOT NULL,
                embedding_model TEXT NOT NULL,
                embedding_dimensions INTEGER NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS memory_embeddings_model_idx "
            "ON memory_embeddings (embedding_model, embedding_dimensions)"
        )
        conn.commit()


def upsert_embedding(
    *, memory_id: str, summary: str, metadata: dict[str, Any], embedding: list[float], model: str
) -> None:
    literal = _literal(embedding)
    with get_vector_connection() as conn:
        conn.execute(
            """
            INSERT INTO memory_embeddings
                (memory_id, summary, metadata, embedding, embedding_model, embedding_dimensions)
            VALUES (%s, %s, %s, %s::vector, %s, %s)
            ON CONFLICT (memory_id) DO UPDATE SET
                summary = EXCLUDED.summary,
                metadata = EXCLUDED.metadata,
                embedding = EXCLUDED.embedding,
                embedding_model = EXCLUDED.embedding_model,
                embedding_dimensions = EXCLUDED.embedding_dimensions,
                updated_at = CURRENT_TIMESTAMP
            """,
            (memory_id, summary, Jsonb(metadata), literal, model, len(embedding)),
        )
        conn.commit()


def similarity_search(*, query_embedding: list[float], model: str, top_k: int = 5) -> list[dict[str, Any]]:
    literal = _literal(query_embedding)
    with get_vector_connection() as conn:
        rows = conn.execute(
            """
            SELECT memory_id, summary, metadata,
                   embedding <=> %s::vector AS distance
            FROM memory_embeddings
            WHERE embedding_model = %s AND embedding_dimensions = %s
            ORDER BY embedding <=> %s::vector
            LIMIT %s
            """,
            (literal, model, len(query_embedding), literal, max(1, min(int(top_k), 100))),
        ).fetchall()
    return [dict(row) for row in rows]

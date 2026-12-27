#!/usr/bin/env python3
"""Copy legacy Chroma collections into the separate PostgreSQL pgvector DB."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import chromadb
from dotenv import load_dotenv

from app.core.embeddings import embedding_space
from app.persistence.vector_store import get_vector_connection, init_vector_schema, upsert_embedding


load_dotenv(ROOT / ".env")
SOURCE_PATH = Path(os.getenv("CHROMA_PATH", str(ROOT / "Databases" / "Chroma"))).expanduser()


def _collection_model(name: str) -> str:
    return "local:chromadb-default" if name.endswith("_local") else embedding_space()


def _collection_rows(collection):
    data = collection.get(include=["embeddings", "documents", "metadatas"])
    embeddings = data.get("embeddings")
    if hasattr(embeddings, "tolist"):
        embeddings = embeddings.tolist()
    return data["ids"], data.get("documents") or [], data.get("metadatas") or [], embeddings or []


def migrate(apply: bool) -> int:
    if not SOURCE_PATH.exists():
        print(f"No Chroma store found at {SOURCE_PATH}")
        return 1

    client = chromadb.PersistentClient(path=str(SOURCE_PATH))
    collections = client.list_collections()
    if not collections:
        print(f"No collections found in {SOURCE_PATH}")
        return 0

    source = []
    print(f"Chroma source: {SOURCE_PATH}")
    for collection in collections:
        ids, documents, metadatas, embeddings = _collection_rows(collection)
        dimension = len(embeddings[0]) if embeddings else None
        print(f"  {collection.name}: {len(ids)} vectors, dimension={dimension}")
        source.append((collection.name, ids, documents, metadatas, embeddings))

    if not apply:
        print("Dry run only. Pass --apply to copy vectors into PostgreSQL.")
        return 0

    init_vector_schema()
    for name, ids, documents, metadatas, embeddings in source:
        model = _collection_model(name)
        for memory_id, summary, metadata, embedding in zip(ids, documents, metadatas, embeddings):
            if not summary or not metadata or not embedding:
                raise RuntimeError(f"Incomplete Chroma record {memory_id!r} in {name!r}")
            upsert_embedding(
                memory_id=str(memory_id),
                summary=str(summary),
                metadata=dict(metadata),
                embedding=[float(value) for value in embedding],
                model=model,
            )

        with get_vector_connection() as conn:
            migrated_ids = {
                row["memory_id"] for row in conn.execute(
                    "SELECT memory_id FROM memory_embeddings WHERE embedding_model = %s",
                    (model,),
                ).fetchall()
            }
        missing = [str(memory_id) for memory_id in ids if str(memory_id) not in migrated_ids]
        if missing:
            raise RuntimeError(f"{len(missing)} vectors from {name!r} are missing after migration")
        print(f"  migrated/verified {name}: {len(ids)} vectors")

    print("Migration finished. Chroma source data was left untouched.")
    return 0


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="copy vectors; default is a count-only preview")
    raise SystemExit(migrate(parser.parse_args().apply))

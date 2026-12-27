import os

import chromadb
from dotenv import load_dotenv

from app.core.embeddings import collection_name, embedding_space, get_embedding, vector_store_backend
from app.persistence.vector_store import upsert_embedding

load_dotenv()


def _chroma_collection():
    client = chromadb.PersistentClient(path=os.getenv("CHROMA_PATH", "Databases/Chroma"))
    return client.get_or_create_collection(name=collection_name())


def add_vector(memory_id: str, summary: str, metadata: dict) -> None:
    embedding = get_embedding(summary)
    if vector_store_backend() == "chroma":
        _chroma_collection().upsert(
            ids=[memory_id], documents=[summary], embeddings=[embedding], metadatas=[metadata]
        )
        return
    upsert_embedding(
        memory_id=memory_id,
        summary=summary,
        metadata=metadata,
        embedding=embedding,
        model=embedding_space(),
    )

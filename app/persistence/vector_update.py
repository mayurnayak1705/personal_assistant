from app.persistence.vector_insert import _chroma_collection
from app.core.embeddings import embedding_space, get_embedding, vector_store_backend
from app.persistence.vector_store import upsert_embedding


def update_vector(memory_id: str, summary: str, metadata: dict) -> str:
    embedding = get_embedding(summary)
    if vector_store_backend() == "chroma":
        _chroma_collection().upsert(
            ids=[memory_id], documents=[summary], embeddings=[embedding], metadatas=[metadata]
        )
        return memory_id
    upsert_embedding(
        memory_id=memory_id,
        summary=summary,
        metadata=metadata,
        embedding=embedding,
        model=embedding_space(),
    )
    return memory_id

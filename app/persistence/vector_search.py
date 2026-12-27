import os

import chromadb
from dotenv import load_dotenv

from app.core.embeddings import collection_name, embedding_space, get_embedding, vector_store_backend
from app.persistence.vector_store import similarity_search as pgvector_similarity_search

load_dotenv()


def similarity_search(query: str, top_k: int = 5):
    query_embedding = get_embedding(query)
    if vector_store_backend() == "chroma":
        client = chromadb.PersistentClient(path=os.getenv("CHROMA_PATH", "Databases/Chroma"))
        collection = client.get_or_create_collection(name=collection_name())
        return collection.query(query_embeddings=[query_embedding], n_results=top_k)
    return pgvector_similarity_search(
        query_embedding=query_embedding,
        model=embedding_space(),
        top_k=top_k,
    )

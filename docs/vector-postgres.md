# Semantic memory in PostgreSQL

Semantic memory vectors are stored in the separate PostgreSQL database named
by `VECTOR_POSTGRES_DB` (default `ai_assistant_vectors`). The main application
database continues to hold the full memory rows. Vector metadata points back to
the source table and record ID, preserving the existing retrieval flow.

The vector database requires the PostgreSQL `vector` extension. After the
extension is installed, set `VECTOR_STORE_BACKEND=pgvector` and run
`python scripts/setup.py`; setup creates the vector database and its
`memory_embeddings` table. The embedding model and dimensions are recorded
with each vector, and search compares only vectors from the same embedding
space. Until then, leave the backend unset (Chroma is the default).

## One-time Chroma migration

Preview the configured Chroma collections and vector counts:

```bash
python scripts/migrate_chroma_to_pgvector.py
```

After the vector database and pgvector extension are available, copy the
existing summaries, metadata, IDs, and embeddings:

```bash
python scripts/migrate_chroma_to_pgvector.py --apply
```

The migration leaves the Chroma source untouched. Keep it until vector counts
and memory retrieval have been checked.

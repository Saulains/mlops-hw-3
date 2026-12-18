"""RAG: индексация корпуса и семантический поиск."""

from app.rag.search import SearchHit, search_knowledge
from app.rag.indexer import index_knowledge, load_documents

__all__ = [
    "SearchHit",
    "index_knowledge",
    "load_documents",
    "search_knowledge",
]

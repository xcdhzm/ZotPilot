"""Search facade using upstream retrieval and context expansion."""
from zotpilot.retriever import Retriever


class QueryEngine:
    def __init__(self, store):
        self.store = store
        self.retriever = Retriever(store)

    def search(self, query: str, top_k: int = 10, *, context_window: int = 1, filters=None):
        if not query.strip():
            raise ValueError("Query must not be empty")
        if top_k < 1 or not 0 <= context_window <= 5:
            raise ValueError("Require top_k > 0 and 0 <= context_window <= 5")
        return self.retriever.search(query, top_k=top_k, context_window=context_window, filters=filters)

    def get_passage_context(self, doc_id: str, chunk_index: int, window: int = 2):
        if not 0 <= window <= 5:
            raise ValueError("window must be between 0 and 5")
        return self.store.get_adjacent_chunks(doc_id, chunk_index, window)

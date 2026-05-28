"""
GraphRAG search module with three retrieval strategies:

1. search_documents_vector  — embed → LanceDB top-5 → single LLM call (~3s)
2. search_documents_local   — graphrag local_search: entity-aware retrieval
                              using entities, relationships, community reports (~10-15s)
3. search_documents_global  — graphrag global_search: map-reduce over community
                              reports for broad thematic queries (~10-15s)

search_documents() is the active alias — change it to switch strategy.
All strategies return {"answer": str, "sources": list[str], "rag_tokens": dict}.
"""
import asyncio
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

import pandas as pd

log = logging.getLogger("graph.graphrag")

GRAPHRAG_ROOT = Path(__file__).resolve().parent / "graphrag"
OUTPUT_DIR = GRAPHRAG_ROOT / "output"


# ---------------------------------------------------------------------------
# Background event loop (for local_search / global_search async calls)
# ---------------------------------------------------------------------------
_bg_loop: asyncio.AbstractEventLoop | None = None
_bg_thread: threading.Thread | None = None


def _get_bg_loop() -> asyncio.AbstractEventLoop:
    global _bg_loop, _bg_thread
    if _bg_loop is None or _bg_loop.is_closed():
        _bg_loop = asyncio.new_event_loop()
        _bg_thread = threading.Thread(target=_bg_loop.run_forever, daemon=True)
        _bg_thread.start()
    return _bg_loop


# ---------------------------------------------------------------------------
# Litellm token tracker (for local_search / global_search internal LLM calls)
# ---------------------------------------------------------------------------
class _LitellmTokenTracker:
    """Captures token usage from litellm calls made by graphrag internally."""

    def __init__(self):
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.llm_calls = 0
        self._lock = threading.Lock()

    def reset(self):
        with self._lock:
            self.prompt_tokens = 0
            self.completion_tokens = 0
            self.llm_calls = 0

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {
                "input": self.prompt_tokens,
                "output": self.completion_tokens,
                "total": self.prompt_tokens + self.completion_tokens,
                "llm_calls": self.llm_calls,
            }

    def _record(self, response_obj):
        usage = getattr(response_obj, "usage", None)
        if usage:
            with self._lock:
                self.prompt_tokens += getattr(usage, "prompt_tokens", 0) or 0
                self.completion_tokens += getattr(usage, "completion_tokens", 0) or 0
                self.llm_calls += 1


_litellm_tracker: _LitellmTokenTracker | None = None


def _ensure_litellm_tracker() -> _LitellmTokenTracker:
    """Install the litellm callback once, return the tracker."""
    global _litellm_tracker
    if _litellm_tracker is not None:
        return _litellm_tracker

    from litellm.integrations.custom_logger import CustomLogger
    import litellm

    tracker = _LitellmTokenTracker()

    class _Callback(CustomLogger):
        def log_success_event(self, kwargs, response_obj, start_time, end_time):
            tracker._record(response_obj)

        async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
            tracker._record(response_obj)

        async def async_log_stream_event(self, kwargs, response_obj, start_time, end_time):
            tracker._record(response_obj)

    litellm.callbacks = [_Callback()]
    _litellm_tracker = tracker
    return tracker


# ---------------------------------------------------------------------------
# Index (loaded once, shared by all strategies)
# ---------------------------------------------------------------------------
def _load_parquet(name: str) -> pd.DataFrame:
    path = OUTPUT_DIR / f"{name}.parquet"
    return pd.read_parquet(path) if path.exists() else pd.DataFrame()


class _GraphRAGIndex:
    """Holds LanceDB vector table + graphrag parquet data + config."""

    def __init__(self):
        import lancedb
        from dotenv import load_dotenv
        from graphrag.config.load_config import load_config

        load_dotenv(GRAPHRAG_ROOT / ".env", override=False)

        # Azure OpenAI credentials (vector search path)
        self.api_key = os.environ["GRAPHRAG_API_KEY"]
        self.api_base = os.environ["GRAPHRAG_API_BASE"]
        self.chat_deployment = os.environ.get("GRAPHRAG_CHAT_DEPLOYMENT", "gpt-4o-mini")
        self.embedding_deployment = os.environ.get("GRAPHRAG_EMBEDDING_DEPLOYMENT", "text-embedding-3-small")
        self.api_version = "2025-01-01-preview"

        # GraphRAG config (local_search / global_search)
        self.config = load_config(GRAPHRAG_ROOT)

        # Parquet data
        self.entities = _load_parquet("entities")
        self.communities = _load_parquet("communities")
        self.community_reports = _load_parquet("community_reports")
        self.text_units = _load_parquet("text_units")
        self.relationships = _load_parquet("relationships")
        self.documents = _load_parquet("documents")

        # LanceDB vector table
        db = lancedb.connect(str(OUTPUT_DIR / "lancedb"))
        self.vector_table = db.open_table("text_unit_text")

        log.info(
            "[graphrag] Index loaded — %d entities, %d relationships, "
            "%d communities, %d text units",
            len(self.entities), len(self.relationships),
            len(self.communities), len(self.text_units),
        )


_index: _GraphRAGIndex | None = None


def _get_index() -> _GraphRAGIndex:
    global _index
    if _index is None:
        log.info("[graphrag] Initialising index...")
        _index = _GraphRAGIndex()
    return _index


# ---------------------------------------------------------------------------
# Shared: source extraction from local/global context_data
# ---------------------------------------------------------------------------
def _extract_sources(context_data, idx: _GraphRAGIndex) -> list[str]:
    """Extract document titles from local_search or global_search context data.

    local_search  → context_data has "sources" (text_unit IDs)
    global_search → context_data has "reports" (community IDs) → resolve via
                    community.text_unit_ids → document titles
    """
    if not isinstance(context_data, dict):
        return []

    doc_id_to_title = idx.documents.set_index("id")["title"].to_dict()
    titles: set[str] = set()

    # Path 1: local_search — "sources" contains text_unit references
    sources_df = context_data.get("sources")
    if isinstance(sources_df, pd.DataFrame) and not sources_df.empty:
        tu_ids = sources_df["id"].tolist()
        matched = idx.text_units[
            idx.text_units["human_readable_id"].astype(str).isin([str(x) for x in tu_ids])
        ]
        for _, row in matched.iterrows():
            title = doc_id_to_title.get(row.get("document_id", ""), "")
            if title:
                titles.add(title.replace(".docx.txt", "").replace(".txt", ""))
        return list(titles)

    # Path 2: global_search — "reports" contains community report IDs
    reports_df = context_data.get("reports")
    if isinstance(reports_df, pd.DataFrame) and not reports_df.empty:
        report_ids = set(str(r) for r in reports_df["id"].tolist())
        matched_communities = idx.communities[
            idx.communities["human_readable_id"].astype(str).isin(report_ids)
        ]
        all_tu_ids: set[str] = set()
        for _, row in matched_communities.iterrows():
            tu_raw = row.get("text_unit_ids", [])
            if isinstance(tu_raw, str):
                import ast
                tu_raw = ast.literal_eval(tu_raw)
            for tu_id in (tu_raw if tu_raw is not None else []):
                all_tu_ids.add(str(tu_id).strip())

        matched_tus = idx.text_units[idx.text_units["id"].isin(all_tu_ids)]
        for _, row in matched_tus.iterrows():
            title = doc_id_to_title.get(row.get("document_id", ""), "")
            if title:
                titles.add(title.replace(".docx.txt", "").replace(".txt", ""))
        return list(titles)

    return []


# ===========================================================================
# Strategy 1: Vector search
# ===========================================================================
def _vector_search_sync(query: str, idx: _GraphRAGIndex) -> dict[str, Any]:
    """Embed → LanceDB top-5 → single LLM call. Returns answer + sources + token usage."""
    from openai import AzureOpenAI

    client = AzureOpenAI(
        api_key=idx.api_key,
        azure_endpoint=idx.api_base,
        api_version=idx.api_version,
    )

    emb = client.embeddings.create(model=idx.embedding_deployment, input=query)
    query_vector = emb.data[0].embedding
    emb_tokens = getattr(emb.usage, "total_tokens", 0)

    results = idx.vector_table.search(query_vector).limit(5).to_pandas()
    chunk_ids = results["id"].tolist()

    chunks = idx.text_units[idx.text_units["id"].isin(chunk_ids)]
    doc_id_to_title = idx.documents.set_index("id")["title"].to_dict()

    sources: list[str] = []
    context_parts: list[str] = []
    for _, row in chunks.iterrows():
        title = (
            doc_id_to_title.get(row.get("document_id", ""), "unknown")
            .replace(".docx.txt", "").replace(".txt", "")
        )
        sources.append(title)
        context_parts.append(f"[{title}]\n{row['text']}")

    context = "\n\n---\n\n".join(context_parts)

    resp = client.chat.completions.create(
        model=idx.chat_deployment,
        messages=[
            {"role": "system", "content": (
                "You are a helpful assistant answering questions about internal company documents. "
                "Use only the provided context. "
                "Answer in the same language as the question. "
                "If the context does not contain the answer, say so clearly."
            )},
            {"role": "user", "content": f"Context:\n{context}\n\nQuestion: {query}"},
        ],
        temperature=0,
    )

    chat_usage = resp.usage
    input_tokens = emb_tokens + (chat_usage.prompt_tokens or 0)
    output_tokens = chat_usage.completion_tokens or 0

    return {
        "answer": resp.choices[0].message.content,
        "sources": list(set(sources)),
        "rag_tokens": {"input": input_tokens, "output": output_tokens, "total": input_tokens + output_tokens, "llm_calls": 2},
    }


async def search_documents_vector(query: str) -> dict[str, Any]:
    """Vector-only search. Runs sync LanceDB + LLM call in a thread."""
    idx = _get_index()
    log.info("[graphrag:vector] query=%r", query)
    t0 = time.time()

    result = await asyncio.to_thread(_vector_search_sync, query, idx)

    log.info("[graphrag:vector] done in %.1fs — %d sources, %d tokens",
             time.time() - t0, len(result["sources"]), result["rag_tokens"]["total"])
    return result


# ===========================================================================
# Strategy 2: GraphRAG local_search (entity-aware)
# ===========================================================================
async def _run_local_search(query: str, idx: _GraphRAGIndex):
    from graphrag.api import local_search
    return await local_search(
        config=idx.config,
        entities=idx.entities,
        communities=idx.communities,
        community_reports=idx.community_reports,
        text_units=idx.text_units,
        relationships=idx.relationships,
        covariates=None,
        community_level=2,
        response_type="Single paragraph",
        query=query,
    )


async def search_documents_local(query: str) -> dict[str, Any]:
    """GraphRAG local_search: entity + relationship + community aware."""
    idx = _get_index()
    tracker = _ensure_litellm_tracker()
    tracker.reset()

    log.info("[graphrag:local] query=%r", query)
    t0 = time.time()

    bg_loop = _get_bg_loop()
    future = asyncio.run_coroutine_threadsafe(_run_local_search(query, idx), bg_loop)
    answer, context_data = await asyncio.wrap_future(future)

    answer_text = answer if isinstance(answer, str) else str(answer)
    sources = _extract_sources(context_data, idx)
    rag_tokens = tracker.snapshot()

    log.info("[graphrag:local] done in %.1fs — %d sources, %d tokens",
             time.time() - t0, len(sources), rag_tokens["total"])
    return {"answer": answer_text, "sources": sources, "rag_tokens": rag_tokens}


# ===========================================================================
# Strategy 3: GraphRAG global_search (community map-reduce)
# ===========================================================================
async def _run_global_search(query: str, idx: _GraphRAGIndex):
    from graphrag.api import global_search
    return await global_search(
        config=idx.config,
        entities=idx.entities,
        communities=idx.communities,
        community_reports=idx.community_reports,
        community_level=1,
        dynamic_community_selection=False,
        response_type="Multiple paragraphs",
        query=query,
    )


async def search_documents_global(query: str) -> dict[str, Any]:
    """GraphRAG global_search: map-reduce over community reports."""
    idx = _get_index()
    tracker = _ensure_litellm_tracker()
    tracker.reset()

    log.info("[graphrag:global] query=%r", query)
    t0 = time.time()

    bg_loop = _get_bg_loop()
    future = asyncio.run_coroutine_threadsafe(_run_global_search(query, idx), bg_loop)
    answer, context_data = await asyncio.wrap_future(future)

    answer_text = answer if isinstance(answer, str) else str(answer)
    sources = _extract_sources(context_data, idx)
    rag_tokens = tracker.snapshot()

    log.info("[graphrag:global] done in %.1fs — %d sources, %d tokens",
             time.time() - t0, len(sources), rag_tokens["total"])
    return {"answer": answer_text, "sources": sources, "rag_tokens": rag_tokens}


# ===========================================================================
# Active alias — change this one line to switch strategy
# ===========================================================================
search_documents = search_documents_vector

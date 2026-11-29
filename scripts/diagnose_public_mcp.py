"""Inspect the public MCP retrieval path without starting FastAPI or a provider client."""

import argparse
import asyncio
import hashlib
import logging
import os
import sqlite3
from contextlib import contextmanager
from getpass import getpass
from importlib.metadata import version
from pathlib import Path
from time import monotonic, time
from uuid import UUID

from anyio import fail_after, to_thread

from app.agentic import tools
from app.agentic.transport import connect_documents
from app.core.config import Settings
from app.core.demo import demo_settings
from app.documents.store import DocumentStore
from app.retrieval.service import RetrievalService

QUESTION = "How many raised beds are in the trial garden?"


class ReadOnlyStore(DocumentStore):
    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True, timeout=15)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            yield connection
        finally:
            connection.close()


def document_scope(store, token=None):
    with store.connect() as db:
        owners = ("shared",)
        if token:
            owner = hashlib.sha256(token.encode()).hexdigest()
            if len(token) != 43 or not db.execute(
                "SELECT 1 FROM demo_sessions WHERE id=? AND expires>?", (owner, time()),
            ).fetchone():
                raise ValueError("Workspace session is unavailable")
            owners = ("shared", owner)
        return frozenset(UUID(row[0]) for row in db.execute(
            "SELECT document_id FROM demo_owners WHERE owner IN (" + ",".join("?" for _ in owners) + ")",
            owners,
        ))


def instrument(obj, name, label, mark):
    method = getattr(obj, name)

    def observed(*args, **kwargs):
        mark(label + "_enter")
        try:
            result = method(*args, **kwargs)
        except Exception as error:
            mark(label + "_error", type(error).__name__)
            raise
        mark(label + "_exit")
        return result

    setattr(obj, name, observed)


async def probe(settings, question, token):
    started = monotonic()

    def mark(event, detail=""):
        print(f"{monotonic() - started:8.3f}s {event} {detail}", flush=True)

    store = ReadOnlyStore(settings.storage_dir.resolve(), demo=True)
    scope = document_scope(store, token)
    if not scope:
        raise RuntimeError("No scoped documents available")
    retrieval = RetrievalService(settings, store)
    for obj, name, label in (
        (retrieval, "search", "retrieval_worker"),
        (store, "indexed_ids", "sqlite_indexed_ids"),
        (store, "indexed_chunk", "sqlite_provenance"),
        (retrieval.embeddings, "_load", "embedding_load"),
        (retrieval.embeddings, "encode", "embedding_encode"),
        (retrieval.vectors, "ensure", "qdrant_collection"),
        (retrieval.vectors, "search", "qdrant_query"),
    ):
        instrument(obj, name, label, mark)

    original_server = tools.StrictDocumentMCP

    class ObservedServer(original_server):
        async def call_tool(self, name, arguments):
            mark("mcp_handler_enter")
            try:
                return await super().call_tool(name, arguments)
            finally:
                mark("mcp_handler_exit")

    def package_versions():
        return " ".join(f"{pkg}={version(pkg)}" for pkg in
                        ("openai-agents", "mcp", "anyio", "httpx", "uvicorn", "torch"))

    max_loop_delay = 0.0

    async def heartbeat():
        nonlocal max_loop_delay
        while True:
            target = monotonic() + 0.1
            await asyncio.sleep(0.1)
            max_loop_delay = max(max_loop_delay, monotonic() - target)

    timer = asyncio.create_task(heartbeat())
    try:
        mark("runtime", package_versions())
        for path in (Path("/sys/fs/cgroup/cpu.max"), Path("/sys/fs/cgroup/memory.max")):
            if path.is_file():
                mark(path.name, path.read_text().strip())
        limiter = to_thread.current_default_thread_limiter()
        mark("limits", f"tool_s={settings.agent_tool_timeout_seconds:g} "
             f"agent_s={settings.agent_timeout_seconds:g} workers={limiter.total_tokens} "
             f"borrowed={limiter.borrowed_tokens} scoped_documents={len(scope)}")
        tools.StrictDocumentMCP = ObservedServer
        for mode in ("mcp_cold", "direct", "mcp_warm"):
            mark(mode + "_start")
            try:
                if mode == "direct":
                    with fail_after(settings.agent_timeout_seconds):
                        result = await to_thread.run_sync(
                            retrieval.search, question, 5, sorted(scope), settings.search_score_threshold,
                            abandon_on_cancel=True,
                        )
                    mark("direct_result", f"sources={len(result['results'])}")
                    continue
                server = tools.make_server(store, retrieval, scope, 5, settings.chat_score_threshold,
                                           scoped_search_only=True)
                with fail_after(settings.agent_timeout_seconds):
                    async with connect_documents(server, settings, scope) as connection:
                        mark("mcp_connected", f"session_read_s={connection.client_session_timeout_seconds:g}")
                        await connection.list_tools()
                        mark("mcp_tools_listed")
                        result = await connection.call_tool("search_documents", {"query": question})
                        call, = connection.calls
                        mark("mcp_result", f"status={call['status']} sources={len(connection.evidence)} "
                             f"tool_ms={call['latency_ms']:.0f} error={bool(result.isError)}")
            except Exception as error:
                mark(mode + "_error", type(error).__name__)
    finally:
        tools.StrictDocumentMCP = original_server
        timer.cancel()
        mark("max_event_loop_lag_ms", f"{max_loop_delay * 1000:.0f}")
        await to_thread.run_sync(retrieval.vectors.client.close)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", action="store_true", help="Privately prompt for an active workspace cookie")
    parser.add_argument("--question", default=QUESTION, help="Retrieval query, never printed or sent to a provider")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    raw = Settings(_env_file=None, openai_api_key=None, demo_live_ai=False)
    if not raw.public_demo:
        raise SystemExit("This probe requires public demo settings.")
    print("tool_timeout_env_override=" + str("agent_tool_timeout_seconds" in raw.model_fields_set), flush=True)
    token = getpass("Active aurora_workspace cookie (hidden): ") if args.workspace else None
    try:
        asyncio.run(probe(demo_settings(raw), args.question, token))
    except Exception as error:
        print(f"probe_error={type(error).__name__}", flush=True)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()

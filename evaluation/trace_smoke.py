"""Synthetic Langfuse transport check. This module never calls OpenAI."""
import argparse
from uuid import uuid4

from langfuse import Langfuse
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.core.config import Settings
from app.core.observability import Observability, span


def main(deliver=False):
    settings = Settings()
    exporter = None if deliver else InMemorySpanExporter()
    if deliver:
        tracing = Observability(settings)
        if tracing.client is None:
            raise SystemExit("Enable Langfuse and configure both project keys before delivery.")
    else:
        client = Langfuse(
            public_key="pk-lf-in-memory-smoke", secret_key="sk-lf-in-memory-smoke",
            tracer_provider=TracerProvider(), span_exporter=exporter,
        )
        tracing = Observability(settings, client)

    run_id = uuid4().hex
    try:
        for mode in ("standard", "agent"):
            with tracing.request(mode, model="synthetic", prompt_version="trace-smoke-v1",
                                 top_k=3, threshold=0) as (_, trace_id, root):
                tracing.update(root, synthetic=True, validation_run_id=run_id)
                if mode == "agent":
                    with span("agent.execution"):
                        with span("mcp.tool", tool="search_documents"):
                            with span("qdrant.retrieval"):
                                pass
                        with span("openai.generation"):
                            pass
                else:
                    for name in ("query.embedding", "qdrant.retrieval", "context.assembly", "openai.generation"):
                        with span(name):
                            pass
            if deliver:
                tracing.score(trace_id, "synthetic_delivery_check", 1,
                              experiment_id=run_id, dataset_version="synthetic-trace", judge_model="none")
            print(f"{mode} synthetic trace ID: {trace_id}")
        tracing.flush()
        if exporter is not None:
            spans = exporter.get_finished_spans()
            by_trace = {item.context.trace_id for item in spans}
            assert len(by_trace) == 2
            for trace in by_trace:
                group = {item.name: item for item in spans if item.context.trace_id == trace}
                root = group["chat.request"]
                if "mcp.tool" in group:
                    assert group["mcp.tool"].parent.span_id == group["agent.execution"].context.span_id
                    assert group["qdrant.retrieval"].parent.span_id == group["mcp.tool"].context.span_id
                    assert group["agent.execution"].parent.span_id == root.context.span_id
                else:
                    assert group["qdrant.retrieval"].parent.span_id == root.context.span_id
            print("Local SDK parentage verified. No traces sent externally.")
        else:
            print("SDK flush requested. Confirm both trace IDs and synthetic scores in Langfuse Cloud.")
    finally:
        tracing.client.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--deliver", action="store_true", help="Send synthetic traces to configured Langfuse Cloud.")
    main(parser.parse_args().deliver)

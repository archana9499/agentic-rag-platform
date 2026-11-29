import asyncio
from types import SimpleNamespace
from uuid import UUID, uuid5

import pytest

from app.documents.store import DocumentStore
from app.agentic.tools import make_server
from app.retrieval.service import point_id
from evaluation.metrics import retrieval_scores
from experiments.adaptive_chunks import NAMESPACE, VERSION, Slice, adapt, deduplicate


def count(texts):
    return [len(text) + 2 for text in texts]


def test_boundary_and_recursive_unicode_offsets():
    text = ("e\u0301😀" * 85)[:254]
    spans, audit, original, replaced = adapt(text, 1, count)
    assert (spans, audit, original, replaced) == ([Slice(0, 254, 0, "", 256)], [], 1, 0)
    text = "e\u0301😀" * 160
    spans, audit, _, replaced = adapt(text, 2, lambda values: [len(value) * 3 + 2 for value in values])
    assert not audit and replaced == 1 and len(spans) == 8
    assert "".join(text[span.start:span.end] for span in spans) == text
    assert all(span.tokens <= 256 for span in spans)
    with pytest.raises(ValueError, match="Single nonblank"):
        adapt("x", 1, lambda values: [257 for value in values])


def test_blank_exclusions_and_alias_precedence():
    text = "a" + " " * 1000 + "b"
    chunks, audit, _, _ = adapt(text, 1, count)
    assert sum(reason == "whitespace_only" and not span.branch for span, reason in audit) == 1
    assert any(span.branch for span, reason in audit if reason == "whitespace_only")
    assert set("".join(text[span.start:span.end] for span in chunks).strip()) >= {"a", "b"}
    base = Slice(0, 3, 2, "", 5)
    kept, aliases = deduplicate([Slice(0, 3, 0, "L", 5), base, Slice(3, 4, 1, "", 3)])
    assert kept[0] == base and len(aliases) == 1
    expected = uuid5(NAMESPACE, f"{VERSION}:{'a'*64}:2:0:3")
    assert base.identity("a"*64, 2) == str(expected)
    assert point_id({"stable_chunk_id":str(expected)}) == str(expected)


def test_page_reads_canonical_whitespace_with_no_chunk_overlap(tmp_path):
    store = DocumentStore(tmp_path)
    store.initialize()
    uid = UUID(int=123)
    text = "a" + " " * 500 + "b"
    with store.connect() as connection:
        connection.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (str(uid), "a.pdf", "a"*64, 1, 1, 2, "[]", 500, 100, "0"))
        connection.execute("CREATE TABLE canonical_pages (document_id TEXT,page_number INTEGER,text TEXT)")
        connection.execute("INSERT INTO canonical_pages VALUES (?,?,?)",(str(uid),1,text))
    page = store.page_excerpt(uid, 1, len(text))
    assert page["text"] == text and page["char_end"] == len(text) and not page["truncated"]
    assert store.page_excerpt(uid, 1, 5)["text"] == text[:5]
    server = make_server(store, None, frozenset({uid}), 5, 0.25)
    result = asyncio.run(server.call_tool("get_document_page", {
        "document_id": str(uid), "page_number": 1, "max_chars": len(text),
    }))
    assert result[1]["text"] == text and result[1]["char_end"] == len(text)


def test_union_of_siblings_covers_evidence_across_boundary():
    spans, _, _, _ = adapt("!" * 500, 1, count)
    hits = [dict(document_id="doc", page_number=1, char_start=s.start, char_end=s.end) for s in spans]
    refs = [SimpleNamespace(document="sha", page=1, start=240, end=260)]
    assert retrieval_scores(hits[:1], refs, {"doc": "sha"}, 2)["gold_span_coverage_at_k"] == 0
    assert retrieval_scores(hits + hits[:1], refs, {"doc": "sha"}, 3)["gold_span_coverage_at_k"] == 1

from types import SimpleNamespace
from uuid import UUID

import pytest

from experiments.freeze_development import canonical, publish, validate_development
from experiments.review import approved_dataset
from experiments.split import DEV


@pytest.fixture
def development(tmp_path):
    documents = [
        SimpleNamespace(id=f"source-{i}", sha256=f"{i:064x}", page_count=2)
        for i in range(7)
    ]
    by_hash = [d.sha256 for d in documents]
    corpus = SimpleNamespace(version="corpus-v1", documents=documents)
    stored = [{"id": str(UUID(int=i)), "sha256": key} for i, key in enumerate(by_hash)]
    for row in stored:
        (tmp_path / f'{row["id"]}.pdf').touch()
    store = SimpleNamespace(uploads=tmp_path, list=lambda: stored,
                            page_excerpt=lambda *_: {"text": "Evidence."})
    rows = []
    references = {}
    for category, count in DEV.items():
        for _ in range(count):
            ident = f"dev-{len(rows) + 1:02}"
            answerable = category != "insufficient_evidence"
            scope = by_hash[:2] if category == "multi_document" else by_hash[:1]
            evidence = [(key, 1) for key in scope] if answerable else []
            if category == "multi_page":
                evidence.append((scope[0], 2))
            rows.append({
                "id": ident, "question": f"Question {ident}?", "category": category,
                "dataset_version": "test", "answerable": answerable,
                "expected_answer": "Evidence." if answerable else None,
                "documents": scope if answerable else by_hash,
                "evidence": [dict(document=key, page=page, start=0, end=9,
                                  text="Evidence.", verification_status="verified")
                             for key, page in evidence],
                "difficulty": "easy", "review_status": "human_reviewed", "review_note": "Test approval",
            })
            references.update({f"{key}:{page}:0:9": [0] for key, page in evidence})
    review = dict(version="test", corpus_version="corpus-v1", questions=rows)
    history = {
        "round_2": {"decisions": [dict(id=row["id"], human_decision="APPROVE") for row in rows]},
        "round_3_decisions": [], "final": {row["id"]: "APPROVED" for row in rows},
    }
    return review, history, corpus, store, references


def check(development, blocked=None):
    review, history, corpus, store, references = development
    return validate_development(review, review, history, corpus, store, blocked or {}, references)


def test_development_passes_and_official_rejects(development):
    review, _, corpus, store, _ = development
    assert len(check(development).questions) == 16
    with pytest.raises(ValueError, match="official category distribution"):
        approved_dataset(review, corpus, store, official=True)


@pytest.mark.parametrize(("change", "message"), [
    ("missing approval", "approval records"),
    ("bad quota", "category allocation"),
    ("wrong excerpt", "does not match the stored page"),
    ("held-out", "outside development"),
])
def test_development_rejects_invalid_review(development, change, message):
    review, history, _, _, _ = development
    row = review["questions"][0]
    if change == "missing approval":
        history["final"].pop(row["id"])
    elif change == "bad quota":
        row["category"] = "ambiguous"
    elif change == "wrong excerpt":
        row["evidence"][0]["text"] = "Incorrect"
    else:
        row["documents"][0] = row["evidence"][0]["document"] = "f" * 64
    with pytest.raises(ValueError, match=message):
        check(development)


def test_development_rejects_blocked_page(development):
    with pytest.raises(ValueError, match="blocked"):
        check(development, {"source-0": [1]})


def test_freeze_refuses_different_bytes(tmp_path):
    target = tmp_path / "frozen"
    files = {"dataset.json": canonical({"z": 1, "a": 2})}
    publish(target, files)
    publish(target, files)
    with pytest.raises(ValueError, match="Existing freeze differs"):
        publish(target, {"dataset.json": b"different"})
    assert (target / "dataset.json").read_bytes() == b'{"a":2,"z":1}'

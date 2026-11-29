"""Validate and freeze a human-approved development split without opening held-out PDFs."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from app.core.config import Settings
from app.documents.processing import chunk_text
from app.documents.service import DocumentService
from evaluation.dataset import Dataset
from experiments.corpus import Corpus, validate
from experiments.review import approved_dataset
from experiments.split import DEV


def read(path):
    return json.loads(path.read_bytes())


def sha256(payload):
    return hashlib.sha256(payload).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def decision_map(records):
    decisions = {record["id"]: record["human_decision"] for record in records}
    if len(decisions) != len(records):
        raise ValueError("Duplicate human decision record.")
    return decisions


def validate_development(review, reviewed, history, corpus, store, blocked, chunk_indices):
    dataset = Dataset.model_validate(review)
    prior = Dataset.model_validate(reviewed)
    ids = {f"dev-{number:02}" for number in range(1, 17)}
    if (dataset.synthetic or {q.id for q in dataset.questions} != ids
            or Counter(q.category for q in dataset.questions) != DEV):
        raise ValueError("Invalid development IDs or category allocation.")
    if len(corpus.documents) != 7 or dataset.corpus_version != corpus.version:
        raise ValueError("Expected the seven-document development corpus.")
    initial = decision_map(history["round_2"]["decisions"])
    final = decision_map(history["round_3_decisions"])
    if (set(initial) != ids or set(initial.values()) - {"APPROVE", "REVISE"}
            or final != {key: "APPROVE" for key in ids if initial[key] == "REVISE"}
            or history["final"] != dict.fromkeys(ids, "APPROVED")
            or any(q.review_status != "human_reviewed" for q in dataset.questions)):
        raise ValueError("Missing or inconsistent human approval records.")
    def content(item):
        return item.model_dump(exclude={
            "review_status": True, "review_note": True,
            "evidence": {"__all__": {"verification_status"}},
        })

    if (dataset.version != prior.version or dataset.corpus_version != prior.corpus_version
            or [content(q) for q in dataset.questions] != [content(q) for q in prior.questions]):
        raise ValueError("Approved content differs from the reviewed version.")
    by_hash = {item.sha256: item for item in corpus.documents}
    for question in dataset.questions:
        if not set(question.documents) <= by_hash.keys():
            raise ValueError(f"{question.id}: document scope outside development.")
        evidence_docs = {ref.document for ref in question.evidence}
        if (question.answerable != (question.category != "insufficient_evidence")
                or (question.answerable and evidence_docs != set(question.documents))
                or (not question.answerable and set(question.documents) != by_hash.keys())
                or (question.category == "multi_document" and len(evidence_docs) < 2)
                or (question.category == "multi_page" and
                    (len(evidence_docs) != 1 or len({ref.page for ref in question.evidence}) < 2))):
            raise ValueError(f"{question.id}: invalid evidence or abstention scope.")
    normalized = {" ".join(q.question.casefold().split()).rstrip("?.!") for q in dataset.questions}
    if len(normalized) != len(ids):
        raise ValueError("Duplicate development question wording.")

    checked = approved_dataset(review, corpus, store)
    if checked != dataset:
        raise ValueError("Approval workflow did not return the complete development set.")
    stored = {row["sha256"]: row for row in store.list()}
    available = {}
    for question in dataset.questions:
        for ref in question.evidence:
            document = by_hash[ref.document]
            if ref.page > document.page_count or ref.page in blocked.get(document.id, []):
                raise ValueError(f"{question.id}: blocked or invalid physical page.")
            page = store.page_excerpt(UUID(stored[ref.document]["id"]), ref.page, 200000)
            chunks = list(chunk_text(page["text"], ref.page, 500, 100))
            position = ref.start
            indices = []
            while position < ref.end:
                chunk = max((c for c in chunks if c.char_start <= position < c.char_end),
                            key=lambda c: c.char_end)
                indices.append(chunk.chunk_index)
                position = chunk.char_end
            available[ref.id] = indices
    if available != chunk_indices:
        raise ValueError("Chunk references differ from the validated review evidence.")
    return dataset


def publish(directory, files):
    if directory.exists():
        if any(not (directory / name).is_file() or (directory / name).read_bytes() != payload
               for name, payload in files.items()):
            raise ValueError("Existing freeze differs or is incomplete; use a new approved version.")
        return
    directory.mkdir(parents=True, exist_ok=False)
    for name, payload in files.items():
        with (directory / name).open("xb") as stream:
            stream.write(payload)


def freeze(corpus_root, review_root, output_root):
    manifest_path = corpus_root / "corpus.json"
    manifest = Corpus.model_validate_json(manifest_path.read_bytes())
    allowed = read(corpus_root / "development-ids.json")
    if len(allowed) != 7 or len(set(allowed)) != 7:
        raise ValueError("Invalid development document allowlist.")
    corpus = Corpus(version=manifest.version, documents=[d for d in manifest.documents if d.id in allowed])
    if len(corpus.documents) != 7:
        raise ValueError("A development document is missing from the corpus.")
    round_two = review_root / "review-round-2"
    round_three = review_root / "review-round-3"
    approved_path = round_three / "development-approved-unfrozen.json"
    history_path = round_three / "decision-history.json"
    reviewed_path = round_two / "development-reviewed.json"
    packet_path = round_two / "revised-review-packet.md"
    absence_path = round_two / "absence-checks.json"
    history = read(history_path)
    if (history["round_2_dataset_sha256"] != sha256(reviewed_path.read_bytes())
            or history["round_2_packet_sha256"] != sha256(packet_path.read_bytes())
            or history["round_2"] != read(round_two / "decision-log.json")):
        raise ValueError("Review history does not identify the preserved reviewed artifacts.")
    evidence = read(round_three / "validation.json")
    corpus_hash = sha256(manifest_path.read_bytes())
    if (evidence["corpus_manifest_sha256"] != corpus_hash
            or evidence["document_sha256"] != {d.id: d.sha256 for d in corpus.documents}):
        raise ValueError("Reviewed document mappings differ from the corpus.")
    validate(corpus, corpus_root / "pdfs")
    restrictions = read(corpus_root / "validation.json")["evidence_exclusions"]
    blocked = {}
    for document in corpus.documents:
        key = document.id
        pages = set(restrictions["textless_pages"].get(key, []))
        pages.update(restrictions["matched_boilerplate_pages"].get(key, []))
        for label in restrictions["requires_separate_verification"].get(key, {}):
            start, *end = map(int, label.split("–"))
            pages.update(range(start, (end or [start])[0] + 1))
        blocked[key] = sorted(pages)
    absence = read(absence_path)
    if any(not absence[key]["round_2_finding"] or absence[key]["round_2_specific_pattern_hits"]
           for key in ("dev-13", "dev-14")):
        raise ValueError("Missing or unresolved abstention review.")
    review = read(approved_path)
    with TemporaryDirectory(dir=review_root) as work:
        service = DocumentService(Settings(_env_file=None, storage_dir=Path(work),
                                           chunk_size=500, chunk_overlap=100))
        service.store.initialize()
        for document in corpus.documents:
            path = corpus_root / "pdfs" / document.filename
            with path.open("rb") as stream:
                row = service.upload(stream, document.filename, path.stat().st_size)
            if (row["sha256"], row["page_count"]) != (document.sha256, document.page_count):
                raise ValueError("Ingested development document differs from the manifest.")
        dataset = validate_development(review, read(reviewed_path), history, corpus,
                                       service.store, blocked, evidence["chunk_indices"])
        try:
            approved_dataset(review, corpus, service.store, official=True)
        except ValueError as error:
            if str(error) != "Approved questions do not match the official category distribution.":
                raise
            official = str(error)
        else:
            raise ValueError("The official gate unexpectedly accepted the development subset.")
    payload = canonical(dataset.model_dump(mode="json"))
    digest = sha256(payload)
    metadata = {
        "freeze_manifest_version": 1, "dataset_schema_version": "evaluation.dataset.Dataset/v1",
        "dataset_version": dataset.version, "scope": "development",
        "dataset_file": "dataset.json", "dataset_sha256": digest,
        "serialization": "UTF-8 JSON; sorted object keys; compact separators; array order preserved; no trailing newline",
        "corpus_version": corpus.version, "corpus_manifest_sha256": corpus_hash,
        "documents": evidence["document_sha256"], "categories": DEV, "human_approvals": 16,
        "review_history_sha256": sha256(history_path.read_bytes()),
        "chunk_indices": evidence["chunk_indices"], "blocked_pages": blocked,
        "abstentions": {key: absence[key]["round_2_finding"] for key in ("dev-13", "dev-14")},
        "absence_review_sha256": sha256(absence_path.read_bytes()),
        "dev_10_visual_fragment_order": [ref.id for q in dataset.questions if q.id == "dev-10" for ref in q.evidence],
        "validation": {"development": "pass", "evidence_spans": len(evidence["chunk_indices"]),
                       "official_full_benchmark": "incomplete", "official_gate_message": official},
    }
    destination = output_root / dataset.version
    publish(destination, {"dataset.json": payload, "manifest.json": canonical(metadata),
                          "dataset.sha256": f"{digest}  dataset.json\n".encode("ascii")})
    return destination, digest


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("corpus-root", "review-root", "output-root"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    try:
        destination, digest = freeze(args.corpus_root, args.review_root, args.output_root)
    except (ValueError, OSError, KeyError) as error:
        parser.exit(2, f"{error}\n")
    print(f"Development PASS; official INCOMPLETE. {destination} | SHA-256 {digest}")


if __name__ == "__main__":
    cli()

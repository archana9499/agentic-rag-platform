import json
from types import SimpleNamespace

import pytest

from evaluation import partition_attestation as att


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    dataset = tmp_path / "dataset.json"
    corpus = tmp_path / "corpus.json"
    ids = tmp_path / "development-ids.json"
    manifest = tmp_path / "manifest.json"
    proof = tmp_path / "attestation.json"
    dataset.write_text("development bytes", encoding="utf-8")
    corpus.write_text("corpus bytes", encoding="utf-8")
    docs = [SimpleNamespace(id=f"doc-{i}", sha256=f"{i:064x}") for i in range(20)]
    dev = {doc.id: doc.sha256 for doc in docs[:7]}
    ids.write_text(json.dumps(list(dev)), encoding="utf-8")
    hashes = {"development": att.file_hash(dataset), "held-out": "1"*64, "combined": "2"*64}
    monkeypatch.setattr(att, "FROZEN_HASHES", hashes)
    monkeypatch.setattr(att, "CORPUS_HASH", att.file_hash(corpus))
    monkeypatch.setattr(att, "load", lambda path: SimpleNamespace(
        version="dev", corpus_version="corpus", synthetic=False, questions=[None]*16))
    monkeypatch.setattr(att, "Corpus", SimpleNamespace(model_validate_json=lambda raw: SimpleNamespace(
        version="corpus", documents=docs)))
    manifest.write_text(json.dumps(dict(scope="development", dataset_version="dev",
        dataset_sha256=hashes["development"], corpus_manifest_sha256=att.CORPUS_HASH,
        documents=dev)), encoding="utf-8")
    verifier = "a"*64
    content = dict(version=att.VERSION, result="PASS", dataset_sha256=hashes, corpus_sha256=att.CORPUS_HASH,
        development_manifest_sha256=att.file_hash(manifest), development_ids_sha256=att.file_hash(ids),
        verification_implementation_sha256=verifier,
        question_counts={"development":16,"held-out":34,"combined":50})
    proof.write_text(json.dumps(content), encoding="utf-8")
    lock = {"partition_attestation":{"sha256":att.file_hash(proof),"verification_implementation_sha256":verifier},
            "splits":{"development":{"retrieval_scope":{"condition":att.DISCOVERY,"split":"development",
            "hashes":sorted(dev.values()),"dataset_hash":hashes["development"]}}}}
    return dataset, corpus, ids, proof, lock, verifier


def test_attestation_accepts_only_development_inputs(bundle):
    dataset, scope = att.admit_attested_development(*bundle)
    assert len(dataset.questions) == 16 and len(scope.hashes) == 7


@pytest.mark.parametrize("fault", ["missing", "tampered", "verifier", "partition", "dataset", "corpus", "allowlist"])
def test_bad_attestation_fails_closed(bundle, fault):
    dataset, corpus, _, proof, lock, _ = bundle
    if fault == "missing":
        proof.unlink()
    elif fault == "tampered":
        proof.write_text("changed", encoding="utf-8")
    elif fault in {"verifier", "partition"}:
        data = json.loads(proof.read_bytes())
        if fault == "verifier":
            data["verification_implementation_sha256"] = "b"*64
        else:
            data["dataset_sha256"]["combined"] = "b"*64
        proof.write_text(json.dumps(data), encoding="utf-8")
        lock["partition_attestation"]["sha256"] = att.file_hash(proof)
    elif fault == "dataset":
        dataset.write_text("changed", encoding="utf-8")
    elif fault == "corpus":
        corpus.write_text("changed", encoding="utf-8")
    else:
        lock["splits"]["development"]["retrieval_scope"]["hashes"] = []
    with pytest.raises(ValueError):
        att.admit_attested_development(*bundle)

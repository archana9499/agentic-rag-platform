"""Content-free bridge between frozen partition verification and development admission."""
import hashlib
import json

from evaluation.dataset import load
from evaluation.protocol import CORPUS_HASH, DISCOVERY, FROZEN_HASHES, RetrievalScope, file_hash
from experiments.corpus import Corpus

VERSION = "development-partition-attestation-v1"


def admit_attested_development(dataset_path, corpus_path, split_path, attestation_path, lock, verifier_sha256):
    pinned = lock["partition_attestation"]
    try:
        raw = attestation_path.read_bytes()
    except OSError as exc:
        raise ValueError("Development partition attestation is unavailable.") from exc
    if attestation_path.is_symlink() or hashlib.sha256(raw).hexdigest() != pinned["sha256"]:
        raise ValueError("Development partition attestation digest differs.")
    attestation = json.loads(raw)
    manifest = dataset_path.with_name("manifest.json")
    expected = {
        "version": VERSION,
        "result": "PASS",
        "dataset_sha256": FROZEN_HASHES,
        "corpus_sha256": CORPUS_HASH,
        "development_manifest_sha256": file_hash(manifest),
        "development_ids_sha256": file_hash(split_path),
        "verification_implementation_sha256": verifier_sha256,
        "question_counts": {"development": 16, "held-out": 34, "combined": 50},
    }
    if (attestation != expected or pinned["verification_implementation_sha256"] != verifier_sha256
            or file_hash(dataset_path) != FROZEN_HASHES["development"] or file_hash(corpus_path) != CORPUS_HASH):
        raise ValueError("Development partition attestation or local identity differs.")
    metadata = json.loads(manifest.read_bytes())
    dataset = load(dataset_path)
    corpus = Corpus.model_validate_json(corpus_path.read_bytes())
    ids = json.loads(split_path.read_bytes())
    docs = {d.id: d.sha256 for d in corpus.documents if d.id in ids}
    if (metadata["scope"] != "development" or metadata["dataset_sha256"] != FROZEN_HASHES["development"]
            or metadata["corpus_manifest_sha256"] != CORPUS_HASH or metadata["dataset_version"] != dataset.version
            or corpus.version != dataset.corpus_version or dataset.synthetic or len(dataset.questions) != 16
            or len(ids) != 7 or len(docs) != 7 or len(corpus.documents) != 20
            or docs != metadata.get("document_sha256", metadata.get("documents"))):
        raise ValueError("Development dataset, manifest, or corpus membership differs.")
    scope = RetrievalScope(DISCOVERY, "development", tuple(sorted(docs.values())), FROZEN_HASHES["development"])
    locked_scope = lock["splits"]["development"]["retrieval_scope"]
    if locked_scope != {"condition": scope.condition, "split": scope.split, "hashes": list(scope.hashes),
                         "dataset_hash": scope.dataset_hash}:
        raise ValueError("Development allowlist differs from locked scope.")
    return dataset, scope

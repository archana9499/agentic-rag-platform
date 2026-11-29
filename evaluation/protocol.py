"""Offline benchmark admission and private artifact boundaries."""
from dataclasses import dataclass
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from uuid import UUID

from evaluation.dataset import load
from experiments.corpus import Corpus
from experiments.freeze_development import canonical
from experiments.split import partition

DISCOVERY = "SPLIT_CORPUS_DISCOVERY"
KNOWN = "KNOWN_DOCUMENT_QA"
PRIVATE_RUNS = Path(__file__).resolve().parents[1] / "experiments/private/evaluation-runs"
FROZEN_HASHES = {
    "development": "4f456c5da7c704b9887d3791a62e24f0d3d8280e1e7a3882bfd1e695cf2dca97",
    "held-out": "3dbf7a33a771d51179c259a71f694a38780407e7674ff2d5a4b6269883049e09",
    "combined": "98e2f0b9001bd572351898bbffc97bc7db66017b4967c61747e70da61cb0d2b7",
}
CORPUS_HASH = "c84ff6937eb4dfbe3f3ba5e8a75608afcf83239e628fbf51cee9add9a6487717"


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass(frozen=True)
class RetrievalScope:
    condition: str
    split: str
    hashes: tuple[str, ...]
    dataset_hash: str

    def __post_init__(self):
        if self.condition not in {DISCOVERY, KNOWN} or self.split not in {"development", "held-out"}:
            raise ValueError("Explicit supported retrieval condition and split required.")
        if not self.hashes or len(set(self.hashes)) != len(self.hashes):
            raise ValueError("Invalid split allowlist.")

    def bind(self, documents):
        if set(documents) != set(self.hashes):
            raise ValueError("Store contains missing, unknown or cross-split documents.")
        mapping = {key: UUID(str(documents[key]["id"])) for key in self.hashes}
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("Duplicate stored document identity.")
        return mapping

    def sources(self, question, mapping):
        if not set(question.documents) <= mapping.keys():
            raise ValueError("Question scope crosses the declared split.")
        keys = self.hashes if self.condition == DISCOVERY else question.documents
        return [mapping[key] for key in keys]


def admit(dataset_path, combined_path, corpus_path, split_path, condition, split):
    """Check the exact frozen component against the official combined split."""
    if (split not in {"development", "held-out"} or file_hash(dataset_path) != FROZEN_HASHES[split]
            or file_hash(combined_path) != FROZEN_HASHES["combined"] or file_hash(corpus_path) != CORPUS_HASH):
        raise ValueError("Inputs do not match the frozen benchmark and corpus checksums.")
    dataset = load(dataset_path)
    combined = load(combined_path)
    corpus = Corpus.model_validate_json(corpus_path.read_bytes())
    dev_ids = json.loads(split_path.read_bytes())
    if len(dev_ids) != 7 or len(set(dev_ids)) != 7 or len(corpus.documents) != 20:
        raise ValueError("Invalid official split document allocation.")
    for path, expected_scope in ((dataset_path, split), (combined_path, "combined")):
        meta = json.loads(path.with_name("manifest.json").read_bytes())
        if (meta["scope"] != expected_scope or meta["dataset_sha256"] != file_hash(path)
                or meta["corpus_manifest_sha256"] != file_hash(corpus_path)):
            raise ValueError("Frozen artifact identity or split mismatch.")
    groups = partition(combined, corpus, dev_ids)
    if split not in groups or dataset.version != json.loads(
            dataset_path.with_name("manifest.json").read_bytes())["dataset_version"]:
        raise ValueError("Unknown split or version.")
    expected = [q.model_copy(update={"dataset_version": dataset.version})
                for q in groups[split].questions]
    if dataset.synthetic or dataset.questions != expected or dataset.corpus_version != corpus.version:
        raise ValueError("Frozen dataset differs from the official split.")
    docs = [d for d in corpus.documents if (d.id in dev_ids) == (split == "development")]
    scoped = Corpus(version=corpus.version, documents=docs)
    doc_hashes = {d.id: d.sha256 for d in docs}
    meta = json.loads(dataset_path.with_name("manifest.json").read_bytes())
    if meta.get("document_sha256", meta.get("documents")) != doc_hashes:
        raise ValueError("Frozen document allowlist differs from corpus split.")
    return dataset, scoped, RetrievalScope(condition, split, tuple(sorted(doc_hashes.values())), file_hash(dataset_path))


def guard_output(path, root=PRIVATE_RUNS):
    """Allow one run-name component under a dedicated private directory."""
    path = Path(path)
    if ".." in path.parts:
        raise ValueError("Output path traversal is prohibited.")
    path = path.absolute()
    root = root.absolute()
    if (path.parent != root or not path.name.isascii()
            or not path.name.replace("-", "").replace("_", "").isalnum()
            or path.name.upper() in {"CON", "PRN", "AUX", "NUL", *(
                f"{prefix}{n}" for prefix in ("COM", "LPT") for n in range(1, 10))}):
        raise ValueError("Use a named run directly under the private evaluation-runs directory.")
    for node in (*reversed(path.parents), path):
        try:
            info = node.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not stat.S_ISDIR(info.st_mode)):
            raise ValueError("Output path crosses a file, link or reparse point.")
    if path.resolve() != path:
        raise ValueError("Unverified output path alias.")
    return path


def source_digest(root):
    digest = hashlib.sha256()
    for directory in ("backend/app", "evaluation", "experiments"):
        paths = sorted((root / directory).rglob("*.py"))
        for path in paths:
            relative = path.relative_to(root)
            if "private" not in relative.parts and "results" not in relative.parts:
                digest.update(canonical([relative.as_posix(), file_hash(path)]))
    return digest.hexdigest()


@contextmanager
def publication(output, *, existing=False, root=PRIVATE_RUNS):
    run = guard_output(output, root=root)
    if (existing and not run.is_dir()) or (not existing and run.exists()):
        raise ValueError("Output directory does not match the requested publication mode.")
    destination = run / "completed" if existing else run
    if destination.exists() or destination.is_symlink():
        raise ValueError("Completed results already exist.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as tmp:
        staged = Path(tmp) / "publication"
        staged.mkdir()
        yield staged
        guard_output(run, root=root)
        if destination.exists() or destination.is_symlink():
            raise ValueError("Completed results already exist.")
        staged.rename(destination)

import argparse
import hashlib
import json
from pathlib import Path
from uuid import UUID

from app.core.config import Settings
from app.documents.service import DocumentService
from app.documents.store import DocumentStore
from app.retrieval.embeddings import EmbeddingService
from app.retrieval.service import RetrievalService
from experiments.corpus import Corpus, import_manifest, validate
from experiments.review import approved_dataset, proposals

WORK = Path(__file__).resolve().parent / "private"


def index_settings(base, corpus, size, overlap):
    if size < 1 or not 0 <= overlap < size:
        raise ValueError("Invalid chunking configuration.")
    metadata = {
        "corpus_version": corpus.version, "corpus_hash": corpus.fingerprint,
        "chunk_size": size, "chunk_overlap": overlap, "embedding": EmbeddingService(base).metadata,
        "distance": "Cosine",
    }
    digest = hashlib.sha256(json.dumps(metadata, sort_keys=True).encode()).hexdigest()[:32]
    metadata["collection"] = f"bench_{digest}"
    path = (WORK / digest).resolve()
    if path.parent != WORK.resolve() or path == base.storage_dir.resolve():
        raise ValueError("Experiment storage collides with existing application storage.")
    return base.model_copy(update={
        "storage_dir": path, "chunk_size": size, "chunk_overlap": overlap,
        "qdrant_collection": metadata["collection"], "experiment_index": metadata,
    })


def prepare(base, corpus, root, size, overlap, *, index=False):
    validate(corpus, root)
    settings = index_settings(base, corpus, size, overlap)
    service = DocumentService(settings)
    service.store.initialize()
    expected = {item.sha256 for item in corpus.documents}
    existing = {item["sha256"]: item for item in service.store.list()}
    if not set(existing) <= expected or any(
        (item["chunk_size"], item["chunk_overlap"]) != (size, overlap) for item in existing.values()
    ):
        raise ValueError("Unexpected documents or chunk settings in experiment storage.")
    retrieval = RetrievalService(settings, service.store) if index else None
    try:
        if retrieval:
            retrieval.vectors.ensure()
        for item in corpus.documents:
            document = existing.get(item.sha256)
            if document is None:
                path = root / item.filename
                with path.open("rb") as stream:
                    document = service.upload(stream, item.filename, path.stat().st_size)
            if (document["sha256"], document["page_count"]) != (item.sha256, item.page_count):
                raise ValueError(f"{item.id}: ingested PDF does not match the manifest.")
            if retrieval:
                # The existing service validates every chunk's MiniLM token length before encoding.
                retrieval.index(UUID(document["id"]))
    finally:
        if retrieval:
            retrieval.vectors.client.close()
    return settings


def cli():
    parser = argparse.ArgumentParser(description="Prepare a local benchmark corpus and reviewed dataset.")
    parser.add_argument("action", choices=["import", "validate", "propose", "prepare", "approve"])
    parser.add_argument("--pdf-root", type=Path)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--version")
    parser.add_argument("--chunk-size", type=int, default=500)
    parser.add_argument("--chunk-overlap", type=int, default=100)
    parser.add_argument("--index", action="store_true")
    parser.add_argument("--official", action="store_true")
    args = parser.parse_args()
    try:
        if args.action == "import":
            if not (args.input and args.version and args.pdf_root):
                raise ValueError("Import requires --input, --version and --pdf-root.")
            corpus = import_manifest(args.version, json.loads(args.input.read_text(encoding="utf-8")), args.pdf_root)
            args.manifest.parent.mkdir(parents=True, exist_ok=True)
            with args.manifest.open("x", encoding="utf-8") as file:
                file.write(corpus.model_dump_json(indent=2))
            return
        corpus = Corpus.model_validate_json(args.manifest.read_bytes())
        if args.action in ("validate", "propose", "prepare"):
            if not args.pdf_root:
                raise ValueError("--pdf-root is required.")
            validate(corpus, args.pdf_root)
        if args.action == "validate":
            print(f"{len(corpus.documents)} PDFs, {sum(item.page_count for item in corpus.documents)} pages. Integrity verified.")
            return
        if args.action == "prepare":
            settings = prepare(Settings(), corpus, args.pdf_root, args.chunk_size, args.chunk_overlap, index=args.index)
            print(f"{settings.qdrant_collection} | {settings.storage_dir} | {'indexed' if args.index else 'ingested'}")
            return
        if not args.output:
            raise ValueError("--output is required.")
        if args.action == "propose":
            if not args.version:
                raise ValueError("--version is required.")
            payload = {"version": args.version, "corpus_version": corpus.version,
                       "questions": proposals(corpus, args.pdf_root, args.version)}
        else:
            if not args.input:
                raise ValueError("--input is required.")
            settings = index_settings(Settings(), corpus, args.chunk_size, args.chunk_overlap)
            payload = approved_dataset(json.loads(args.input.read_text(encoding="utf-8")),
                                       corpus, DocumentStore(settings.storage_dir), official=args.official).model_dump(mode="json")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as file:
            json.dump(payload, file, indent=2, ensure_ascii=False)
    except Exception as error:
        parser.exit(2, f"{type(error).__name__}: {error}\n")


if __name__ == "__main__":
    cli()

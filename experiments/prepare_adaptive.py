"""Build the two approved amended indexes using verified local resources."""
import hashlib
import json
import math
import os
import shutil
import stat
import time
from importlib.metadata import version as package_version
from pathlib import Path
from uuid import UUID

import httpx
import pymupdf
from app.core.config import Settings
from app.documents.store import DocumentStore
from app.retrieval.embeddings import EmbeddingService
from app.retrieval.service import RetrievalService, point_id
from experiments.adaptive_chunks import LIMIT, VERSION, adapt
from experiments.corpus import validate
from experiments.prepare import index_settings
from evaluation.protocol import CORPUS_HASH, DISCOVERY, FROZEN_HASHES, admit, file_hash, source_digest

PRIVATE = Path("experiments/private").resolve()
PACKET = PRIVATE / "phase-7e-chunking-amendment"
OUT = PACKET / "execution-b2"
ROOT = PRIVATE / "phase-7b-5"
APPROVALS = PRIVATE / "phase-7e-authorization-b"
ENDPOINT = "http://127.0.0.1:6333"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def write(name, data):
    path = OUT / name
    temporary = path.with_suffix(".tmp")
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, sort_keys=True)
    temporary.replace(path)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def integrity():
    fixed = PRIVATE / "phase-7d-heldout/frozen/phase-7d-final-v1"
    combined = fixed / "phase-7d-combined-50-v1/dataset.json"
    paths = {"development": PRIVATE / "phase-7c-dev/frozen/phase-7c-development-v1/dataset.json",
             "held-out": fixed / "phase-7d-heldout-v1/dataset.json", "combined": combined}
    corpus_path = ROOT / "corpus.json"
    prior = read(PRIVATE / "phase-7e-readiness/offline-integrity.json")["frozen"]
    for split, path in paths.items():
        require(file_hash(path) == FROZEN_HASHES[split], "Frozen dataset checksum mismatch")
        require(file_hash(path.with_name("manifest.json")) == prior[split]["manifest_sha256"], "Frozen manifest mismatch")
    require(file_hash(corpus_path) == CORPUS_HASH, "Corpus manifest mismatch")
    a = PRIVATE / "phase-7e-authorization-a"
    approved = read(a / "approval-events/2026-11-23-authorization-a-approved.json")
    require(all(file_hash(a / n) == h for n, h in approved["verified_documents_sha256"].items()), "Authorization A packet mismatch")
    event = read(APPROVALS / "approval-events/2026-11-25-authorization-b2-approved.json")
    require(all(file_hash(PACKET / n) == h for n, h in event["reviewed"].items()), "Authorization B.2 packet mismatch")
    groups = {}
    observed = set()
    for split in ("development", "held-out"):
        _, subset, scope = admit(paths[split], combined, corpus_path, ROOT / "development-ids.json", DISCOVERY, split)
        require(not observed.intersection(scope.hashes), "Cross-split sources")
        observed.update(scope.hashes)
        validate(subset, ROOT / "pdfs")
        groups[split] = subset
    require(len(observed) == 20, "Invalid union of split sources")
    return groups


def plans(groups, cache, client):
    inventory = read(PACKET / "proposed-index-inventories.json")
    policy = inventory["policy"]
    require(policy["version"] == VERSION and digest(policy) == inventory["policy_sha256"] ==
            "e8cb9244260eb6bc7df9745c33f98daa3401194d22af7160cce07cadf199f2d0", "Policy identity mismatch")
    require(pymupdf.VersionBind == "1.28.2", "Extractor version mismatch")
    require(all(file_hash(Path(cache["cache_path"]) / x["name"]) == x["sha256"] for x in cache["files"]),
            "Model cache file mismatch")
    require(all(file_hash(Path(cache["cache_path"]) / n) == h for n, h in policy["tokenizer_files"].items()), "Tokenizer mismatch")
    require(Path(os.environ["HF_HUB_CACHE"]).resolve() in Path(cache["cache_path"]).resolve().parents,
            "Execution cache differs from verified cache")
    base = Settings()
    require(base.qdrant_url.rstrip("/") in {ENDPOINT, "http://localhost:6333"}, "Qdrant settings are not approved loopback")
    require((base.embedding_model, base.embedding_revision, base.embedding_dimensions) ==
            (cache["repository"], policy["model_revision"], 384), "Model identity mismatch")
    info = client.get("/").raise_for_status().json()
    require(info["title"] == "qdrant - vector search engine", "Loopback Qdrant not available")
    names = {x["name"] for x in client.get("/collections").raise_for_status().json()["result"]["collections"]}
    resolved = {}
    for split, corpus in groups.items():
        expected = inventory["splits"][split]
        original = index_settings(base, corpus, 500, 100)
        spec = {k: v for k, v in original.experiment_index.items() if k != "collection"}
        spec.update(adaptive_policy_sha256=digest(policy), extractor_version=pymupdf.VersionBind)
        require(spec == expected["identity_fields"], "Index identity fields differ")
        full = digest(spec)
        immutable = {"development": "4a49e51cd38f4a75cbfe3c4a3ed5a11fabd37824186035bfcbd876e8a0169ba9",
                     "held-out": "7e989a8977c6da42d0f69ca30b45bc7341c3cc7e20b93cdb600c8da5a1a91a04"}
        require(full == immutable[split], "Full index identity differs")
        cfg = original.model_copy(update=dict(storage_dir=PRIVATE / full[:32], qdrant_url=ENDPOINT,
                                               qdrant_collection=expected["proposed_collection"],
                                               experiment_index=dict(spec, collection=expected["proposed_collection"])))
        require(str(cfg.storage_dir.relative_to(PRIVATE)).lower() == full[:32], "Unsafe SQLite target")
        require(not os.path.lexists(cfg.storage_dir) and cfg.qdrant_collection not in names, "Target collision")
        resolved[split] = (corpus, cfg, expected, full)
    storage = shutil.disk_usage(PRIVATE)
    require(all(not getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                for path in (PRIVATE, *PRIVATE.parents)), "Private path crosses a reparse point")
    require(storage.free > 512 * 1024**2 and os.access(PRIVATE, os.W_OK), "Insufficient writable private storage")
    return base, resolved, info["version"], storage.free


def pages(pdf_path):
    with pymupdf.open(pdf_path) as pdf:
        return [page.get_text("text", sort=True).strip() for page in pdf]


def reproduce(resolved, model):
    require(model.max_seq_length == LIMIT and model.tokenizer.num_special_tokens_to_add(pair=False) == 2
            and model.get_embedding_dimension() == 384, "Unexpected local model parameters")
    def count(texts):
        return [len(ids) for ids in model.tokenizer(texts, truncation=False, add_special_tokens=True,
                                                     verbose=False)["input_ids"]]
    output, identities = {}, set()
    for split, (corpus, _, expected, _) in resolved.items():
        docs = {}
        for doc in corpus.documents:
            canonical = pages(ROOT / "pdfs" / doc.filename)
            coordinates, audit, index = [], [], []
            original = replaced = uncovered = nonspace = 0
            for number, page in enumerate(canonical, 1):
                spans, excluded, old_count, old_over = adapt(page, number, count)
                original += old_count
                replaced += old_over
                mask = bytearray(len(page))
                for ordinal, span in enumerate(spans):
                    ident = span.identity(doc.sha256, number)
                    require(ident not in identities, "Stable identity collision")
                    identities.add(ident)
                    text = page[span.start:span.end]
                    require(text.strip() and span.tokens <= LIMIT, "Invalid chunk text or token count")
                    mask[span.start:span.end] = bytes([1]) * len(text)
                    coordinates.append(span.coordinate(number))
                    index.append((number, ordinal, span.start, span.end, text, ident, VERSION, span.parent, span.branch, span.tokens))
                require(all(hit or char.isspace() for hit, char in zip(mask, page, strict=True)), "Lost source text")
                uncovered += len(page) - sum(mask)
                nonspace += sum(not ch.isspace() for ch in page)
                audit.extend((number, span.parent, span.branch, span.start, span.end, reason) for span, reason in excluded)
            actual = dict(original=original, proposed=len(index), replaced_overlength=replaced, round_trip_chunks=len(index),
                          unchanged=sum(not row[8] for row in index), retained_subchunks=sum(bool(row[8]) for row in index),
                          excluded_base_blanks=sum(not row[2] and row[-1] == "whitespace_only" for row in audit),
                          excluded_blank_descendants=sum(bool(row[2]) and row[-1] == "whitespace_only" for row in audit),
                          duplicate_coordinate_candidates=sum(row[-1] == "duplicate_coordinates" for row in audit),
                          remaining_incompatible=0, proposed_max_tokens=max(row[-1] for row in index),
                          physical_pages=len(canonical), text_pages=sum(bool(page) for page in canonical),
                          proposed_covered_nonwhitespace=nonspace)
            approved = expected["documents"][doc.id]
            require(all(approved.get(k, 0) == v for k, v in actual.items()), f"Inventory mismatch: {doc.id}")
            require(digest(coordinates) == approved["coordinate_inventory_sha256"], f"Coordinate digest mismatch: {doc.id}")
            require(sum(map(len, canonical))-uncovered == approved["proposed_covered_characters"], "Coverage mismatch")
            docs[doc.sha256] = (canonical, index, audit, doc.id, actual, digest(coordinates))
        output[split] = docs
    return output


def persist(cfg, corpus, data, ledger):
    # Reuse the existing PDF upload, verification, naming and baseline schema.
    from app.documents.service import DocumentService
    require(not os.path.lexists(cfg.storage_dir), "SQLite target collision")
    cfg.storage_dir.mkdir()
    ledger["resources"][str(cfg.storage_dir)] = "owned; uploads and database within this directory"
    write("resource-creation-ledger.json", ledger)
    service = DocumentService(cfg)
    store = service.store
    store.initialize()
    for entry in corpus.documents:
        source = ROOT / "pdfs" / entry.filename
        with source.open("rb") as stream:
            service.upload(stream, entry.filename, source.stat().st_size)
    with store.connect() as con:
        for name, kind in (("stable_chunk_id", "TEXT"), ("policy_version", "TEXT"), ("parent_ordinal", "INTEGER"),
                           ("branch_path", "TEXT"), ("token_count", "INTEGER")):
            con.execute(f"ALTER TABLE chunks ADD COLUMN {name} {kind}")
        con.execute("CREATE UNIQUE INDEX stable_chunks ON chunks (stable_chunk_id)")
        con.execute("CREATE TABLE canonical_pages (document_id TEXT REFERENCES documents(id) ON DELETE CASCADE, page_number INTEGER, text TEXT, PRIMARY KEY(document_id,page_number))")
        con.execute("CREATE TABLE chunk_audit (document_id TEXT REFERENCES documents(id) ON DELETE CASCADE, page_number INTEGER, parent_ordinal INTEGER, branch_path TEXT, char_start INTEGER, char_end INTEGER, reason TEXT)")
        for row in store.list():
            uid = row["id"]
            canonical, indices, audit, *_ = data[row["sha256"]]
            con.execute("DELETE FROM chunks WHERE document_id = ?", (uid,))
            con.executemany("INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?,?,?,?)", [(uid,*chunk) for chunk in indices])
            con.executemany("INSERT INTO canonical_pages VALUES (?,?,?)", [(uid,n,page) for n,page in enumerate(canonical,1)])
            con.executemany("INSERT INTO chunk_audit VALUES (?,?,?,?,?,?,?)", [(uid,*item) for item in audit])
            con.execute("UPDATE documents SET chunk_count = ? WHERE id = ?", (len(indices),uid))
    verified = {}
    require({r["sha256"] for r in store.list()} == data.keys(), "Unexpected SQLite document membership")
    for row in store.list():
        uid = UUID(row["id"])
        canonical, index, audit, key, counts, coordinates = data[row["sha256"]]
        require(file_hash(store.uploads / f"{uid}.pdf") == row["sha256"], "Stored PDF hash differs")
        detail = store.detail(uid,0,len(index)+1)
        fields = ("page_number","chunk_index","char_start","char_end","text","stable_chunk_id",
                  "policy_version","parent_ordinal","branch_path","token_count")
        require(index == [tuple(x[n] for n in fields) for x in detail["chunks"]], "SQLite chunk readback differs")
        for number, page in enumerate(canonical,1):
            require(store.page_excerpt(uid,number,len(page)+1)["text"] == page, "Canonical page readback differs")
        with store.connect() as con:
            observed = con.execute("SELECT page_number,parent_ordinal,branch_path,char_start,char_end,reason FROM chunk_audit WHERE document_id = ? ORDER BY rowid",(str(uid),)).fetchall()
        require(audit == [tuple(x) for x in observed], "Audit readback differs")
        verified[key] = dict(source_sha256=row["sha256"],uuid=str(uid),coordinate_inventory_sha256=coordinates,**counts)
    ledger["resources"][str(store.database)] = "verified SQLite"
    ledger["resources"].update({str(store.uploads / f"{row['uuid']}.pdf"):"verified PDF copy" for row in verified.values()})
    write("resource-creation-ledger.json", ledger)
    return store, verified


def populate(cfg, store, docs, model, ledger):
    retrieval = RetrievalService(cfg, store)
    retrieval.embeddings.model = model
    vectors = retrieval.vectors
    vectors.client.close()
    vectors.client = httpx.Client(base_url=ENDPOINT, trust_env=False, follow_redirects=False, timeout=30)
    expected = {}
    try:
        require(not vectors.ensure(create=False), "Collection collision")
        ledger["resources"][cfg.qdrant_collection] = "create requested; ownership unconfirmed"
        write("resource-creation-ledger.json", ledger)
        vectors._request("PUT", "", json=dict(vectors=vectors.vector_config,
                          metadata=dict(embedding=vectors.embedding, experiment=vectors.experiment)))
        ledger["resources"][cfg.qdrant_collection] = "created by this attempt"
        write("resource-creation-ledger.json", ledger)
        for doc in docs.values():
            uid = UUID(doc["uuid"])
            retrieval.index(uid)
            for batch in retrieval._batches(uid,retrieval._document(uid)):
                expected.update({point_id(chunk):chunk for chunk in batch})
            require(vectors.count(str(uid)) == doc["proposed"], "Per-document point count differs")
        ledger["stage"] = "independent Qdrant verification"
        write("resource-creation-ledger.json",ledger)
        require(vectors.ensure(create=False), "Qdrant schema mismatch")
        cursor, seen = None, set()
        while True:
            params = dict(limit=128,with_payload=True,with_vector=True)
            if cursor is not None:
                params["offset"] = cursor
            result = vectors._request("POST","/points/scroll",json=params)
            for point in result["points"]:
                ident, vector = str(point["id"]), point["vector"]
                require(ident in expected and ident not in seen and point["payload"] == expected[ident], "Point provenance differs")
                require(len(vector)==384 and all(math.isfinite(x) for x in vector)
                        and abs(math.sqrt(sum(x*x for x in vector))-1)<1e-4, "Stored vector incompatible")
                seen.add(ident)
            cursor = result["next_page_offset"]
            if cursor is None:
                break
        require(seen == expected.keys() and len(seen) == sum(d["proposed"] for d in docs.values()), "Exact point inventory differs")
        require(store.indexed_ids(retrieval.target) == {d["uuid"] for d in docs.values()}, "SQLite index state differs")
        provenance = digest(sorted((ident, chunk["source_fingerprint"]) for ident,chunk in expected.items()))
        return dict(points=len(seen),payload_provenance_sha256=provenance,
                    collection_metadata=vectors._request("GET","")["config"],index_target=retrieval.target)
    finally:
        vectors.client.close()


def main():
    OUT.mkdir(exist_ok=True)
    ledger_file = OUT / "resource-creation-ledger.json"
    require(not ledger_file.exists(), "Execution ledger already exists")
    ledger = dict(status="BLOCKED_AT_PREFLIGHT",stage="integrity and environment",resources={})
    write("resource-creation-ledger.json",ledger)
    started = time.perf_counter()
    try:
        require(os.environ.get("HF_HUB_OFFLINE") == os.environ.get("TRANSFORMERS_OFFLINE") == "1", "Offline modes required")
        groups = integrity()
        cache = read(APPROVALS / "execution-b1/model-cache-verification.json")
        with httpx.Client(base_url=ENDPOINT,trust_env=False,follow_redirects=False,timeout=5) as client:
            base, resolved, version, free = plans(groups,cache,client)
        import ctypes
        counters = (ctypes.c_ulonglong * 8)()
        counters[0] = ctypes.sizeof(counters)
        require(ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(counters)), "RAM inspection failed")
        require(counters[2] > 768*1024**2,"Insufficient available RAM")
        import torch
        torch.set_num_threads(min(4,torch.get_num_threads()))
        model = EmbeddingService(base)._load()
        ledger["stage"] = "mechanical inventory verification"
        data = reproduce(resolved, model)
        write("preflight.json",dict(status="PASSED",disk_free=free,ram_available=counters[2],
              qdrant_version=version,model_revision=cache["revision"],tokenizer_limit=LIMIT,extractor=pymupdf.VersionBind,
              dependencies={name:package_version(name) for name in
                            ("pymupdf","torch","transformers","sentence-transformers","httpx","huggingface-hub")},
              model_files=cache["files"],cache_path=cache["cache_path"],frozen_checksums=FROZEN_HASHES,corpus_sha256=CORPUS_HASH))
        print("Preflight and all per-document coordinate digests passed.",flush=True)
        ledger["status"] = "PARTIALLY_PREPARED"
        persisted = {}
        for split,(corpus,cfg,_,full) in resolved.items():
            ledger["stage"] = f"{split} SQLite preparation"
            name = f"{split}-amended-manifest.json"
            write(name,dict(corpus=corpus.model_dump(mode="json"),index=cfg.experiment_index,identity_sha256=full))
            ledger["resources"][name] = "amended split manifest"
            store, docs = persist(cfg,corpus,data[split],ledger)
            persisted[split] = (cfg,store,docs,full)
            print(split,"SQLite verified",len(docs),sum(x["proposed"] for x in docs.values()),flush=True)
        require(len({x["uuid"] for _,_,docs,_ in persisted.values() for x in docs.values()})==20,"Duplicate SQLite UUID across split")
        results = {}
        for split,(cfg,store,docs,full) in persisted.items():
            ledger["stage"] = f"{split} vector population"
            result = populate(cfg,store,docs,model,ledger)
            result.update(documents=docs,sqlite_path=str(store.database),sqlite_sha256=file_hash(store.database),
                          collection=cfg.qdrant_collection,approved_identity_sha256=full)
            result["stored_fingerprint_sha256"] = digest({k:result[k] for k in
                ("approved_identity_sha256","sqlite_sha256","payload_provenance_sha256","points")})
            results[split] = result
            write("actual-index-inventories.json",results)
            print(split,"verified vectors",result["points"],flush=True)
        write("index-fingerprints.json",{split:{k:v for k,v in row.items() if "sha256" in k} for split,row in results.items()})
        ledger.update(status="PREPARED_AND_VERIFIED",stage=None,elapsed_seconds=time.perf_counter()-started,
                      batch_size=base.embedding_batch_size,torch_threads=torch.get_num_threads(),
                      code_sha256=source_digest(PRIVATE.parents[1]))
    except BaseException as exc:
        if "independent Qdrant verification" == ledger["stage"]:
            ledger["status"] = "VERIFICATION_FAILED"
        ledger["error"] = type(exc).__name__ + ": " + str(exc)
        raise
    finally:
        try:
            integrity()
            ledger["final_integrity"] = "passed"
        finally:
            write("resource-creation-ledger.json",ledger)


if __name__ == "__main__":
    main()


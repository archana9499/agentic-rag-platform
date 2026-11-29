"""Partition an explicitly approved benchmark by document scope."""
import argparse
import json
from collections import Counter
from pathlib import Path

from evaluation.dataset import load
from experiments.corpus import Corpus
from experiments.review import TARGET

DEV = {
    "factual": 4, "multi_page": 2, "multi_document": 2, "ambiguous": 2,
    "long_document": 2, "insufficient_evidence": 2, "agent_tools": 2,
}


def partition(dataset, corpus, development_ids):
    if (dataset.synthetic or dataset.corpus_version != corpus.version
            or Counter(row.category for row in dataset.questions) != TARGET):
        raise ValueError("Use the officially approved 50-question dataset for this corpus.")
    documents = {item.id: item.sha256 for item in corpus.documents}
    if not development_ids or not set(development_ids) < documents.keys():
        raise ValueError("Development document IDs must be a nonempty proper subset of the manifest.")
    development = {documents[key] for key in development_ids}
    held_out = set(documents.values()) - development
    groups = {"development": [], "held-out": []}
    seen_questions = set()
    for row in dataset.questions:
        if (row.review_status != "human_reviewed" or not row.review_note
                or row.dataset_version != dataset.version
                or any(span.verification_status != "verified" for span in row.evidence)):
            raise ValueError(f"{row.id}: human approval or evidence verification is missing.")
        normalized = " ".join(row.question.casefold().split()).rstrip("?.!")
        if normalized in seen_questions:
            raise ValueError(f"{row.id}: duplicate question wording.")
        seen_questions.add(normalized)
        scope = set(row.documents)
        if scope <= development:
            groups["development"].append(row)
        elif scope <= held_out:
            groups["held-out"].append(row)
        else:
            raise ValueError(f"{row.id}: document scope crosses splits or is outside the corpus.")
    if Counter(row.category for row in groups["development"]) != DEV:
        raise ValueError("Development questions do not match the 16-question category allocation.")
    return {
        name: dataset.model_copy(update={"questions": rows})
        for name, rows in groups.items()
    }


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--development-ids", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--confirm-human-approval", action="store_true", required=True)
    args = parser.parse_args()
    try:
        ids = json.loads(args.development_ids.read_text(encoding="utf-8"))
        if not isinstance(ids, list) or not all(isinstance(item, str) for item in ids):
            raise ValueError("Development IDs must be a JSON array of manifest document IDs.")
        datasets = partition(load(args.dataset), Corpus.model_validate_json(args.manifest.read_bytes()), ids)
        args.output.mkdir(parents=True, exist_ok=False)
        for name, dataset in datasets.items():
            (args.output / f"{name}.json").write_text(dataset.model_dump_json(indent=2), encoding="utf-8")
    except (ValueError, OSError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    cli()

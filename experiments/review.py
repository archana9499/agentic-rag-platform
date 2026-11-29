from collections import Counter
import re

import pymupdf

from evaluation.dataset import Dataset, resolve

TARGET = {
    "factual": 12, "multi_page": 8, "multi_document": 8, "ambiguous": 6,
    "long_document": 6, "insufficient_evidence": 5, "agent_tools": 5,
}


def proposals(corpus, root, version):
    drafts = []
    for item in corpus.documents:
        with pymupdf.open(root / item.filename) as pdf:
            for page in pdf:
                excerpt = page.get_text("text", sort=True).strip()[:300].rstrip()
                if not excerpt:
                    continue
                number = re.search(r"\b(?:\d+(?:[.,]\d+)?|one|two|three|four|five|six|seven|eight|nine|ten|twelve|forty)\b",
                                   excerpt, flags=re.IGNORECASE)
                prompt = f"What does page {page.number + 1} of {item.filename} say in the cited passage?"
                if number:
                    missing = excerpt[:number.start()] + "[blank]" + excerpt[number.end():]
                    prompt = f"In {item.filename}, what fills the blank in this passage? {missing}"
                drafts.append({
                    "id": f"{item.id}-{page.number + 1}",
                    "question": prompt,
                    "expected_answer": None, "answerable": True,
                    "documents": [item.sha256], "category": "factual", "difficulty": "easy",
                    "dataset_version": version, "review_status": "draft", "review_note": "",
                    "evidence": [{"document": item.sha256, "page": page.number + 1,
                                  "start": 0, "end": len(excerpt), "text": excerpt,
                                  "verification_status": "unverified"}],
                })
                if len(drafts) >= 500:
                    return drafts
    return drafts


def approved_dataset(review, corpus, store, *, official=False):
    if review["corpus_version"] != corpus.version:
        raise ValueError("Review and corpus versions differ.")
    hashes = {item.sha256 for item in corpus.documents}
    questions = []
    for row in review["questions"]:
        if row["review_status"] != "human_reviewed":
            continue
        if (row.get("dataset_version") != review["version"] or not (row.get("review_note") or "").strip()
                or any(item.get("verification_status") != "verified" for item in row["evidence"])
                or not set(row["documents"]) <= hashes):
            raise ValueError(f"{row['id']}: incomplete approval or invalid evidence scope.")
        questions.append(row)
    dataset = Dataset.model_validate({
        "version": review["version"], "corpus_version": corpus.version, "questions": questions,
    })
    if official and Counter(item.category for item in dataset.questions) != TARGET:
        raise ValueError("Approved questions do not match the official category distribution.")
    resolve(dataset, store, require_indexed=False)
    return dataset

from types import SimpleNamespace

import pytest

from evaluation.dataset import Dataset
from experiments.review import TARGET
from experiments.split import DEV, partition


@pytest.fixture
def approved():
    documents = [
        SimpleNamespace(id="dev", sha256="a" * 64),
        SimpleNamespace(id="held", sha256="b" * 64),
    ]
    rows = []
    for category, total in TARGET.items():
        for position in range(total):
            index = len(rows)
            document = documents[position >= DEV[category]]
            rows.append(dict(
                id=f"test-{index}", question=f"Test item {index}?", category=category,
                answerable=False, evidence=[], documents=[document.sha256],
                difficulty="medium", review_status="human_reviewed",
                dataset_version="test", review_note="Unit test fixture",
            ))
    dataset = Dataset(version="test", corpus_version="test-corpus", questions=rows)
    return dataset, SimpleNamespace(version="test-corpus", documents=documents)


def test_partition_preserves_counts_and_scope(approved):
    dataset, corpus = approved
    groups = partition(dataset, corpus, ["dev"])
    assert [len(group.questions) for group in groups.values()] == [16, 34]
    for group, document in zip(groups.values(), corpus.documents, strict=True):
        assert all(row.documents == [document.sha256] for row in group.questions)


def test_partition_rejects_cross_split_scope(approved):
    dataset, corpus = approved
    dataset.questions[0].documents = [item.sha256 for item in corpus.documents]
    with pytest.raises(ValueError, match="scope crosses splits"):
        partition(dataset, corpus, ["dev"])


def test_partition_rejects_unreviewed_question(approved):
    dataset, corpus = approved
    dataset.questions[0].review_status = "draft"
    with pytest.raises(ValueError, match="human approval"):
        partition(dataset, corpus, ["dev"])

"""Approved evaluation-only adaptive chunk coordinates."""
from dataclasses import dataclass
from uuid import UUID, uuid5

from app.documents.processing import chunk_text

VERSION = "page-char-500-100-token-bisect-v1"
NAMESPACE = UUID("7dc2ab8c-450c-4c9a-a086-57f61b3688ff")
LIMIT = 256


@dataclass(frozen=True, order=True)
class Slice:
    start: int
    end: int
    parent: int
    branch: str
    tokens: int

    def coordinate(self, page):
        return [page, self.start, self.end, self.parent, self.branch, self.tokens]

    def identity(self, sha, page):
        return str(uuid5(NAMESPACE, f"{VERSION}:{sha}:{page}:{self.start}:{self.end}"))


def deduplicate(candidates):
    winners, aliases = {}, []
    for span in sorted(candidates, key=lambda row: (bool(row.branch), row.parent, row.branch)):
        location = (span.start, span.end)
        if location in winners:
            aliases.append((span, "duplicate_coordinates"))
        else:
            winners[location] = span
    return sorted(winners.values()), aliases


def adapt(page, number, count):
    base = list(chunk_text(page, number, 500, 100))
    lengths = count([chunk.text for chunk in base]) if base else []
    candidates, audit = [], []
    replaced = 0

    def visit(span):
        text = page[span.start:span.end]
        if not text.strip():
            audit.append((span, "whitespace_only"))
        elif span.tokens <= LIMIT:
            candidates.append(span)
        else:
            midpoint = (span.start + span.end) // 2
            if midpoint == span.start:
                raise ValueError("Single nonblank character exceeds tokenizer limit.")
            left, right = count([page[span.start:midpoint], page[midpoint:span.end]])
            visit(Slice(span.start, midpoint, span.parent, span.branch + "L", left))
            visit(Slice(midpoint, span.end, span.parent, span.branch + "R", right))

    for chunk, tokens in zip(base, lengths, strict=True):
        replaced += bool(chunk.text.strip()) and tokens > LIMIT
        visit(Slice(chunk.char_start, chunk.char_end, chunk.chunk_index, "", tokens))
    kept, aliases = deduplicate(candidates)
    return kept, audit + aliases, len(base), replaced

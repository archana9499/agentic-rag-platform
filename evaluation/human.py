"""Private, versioned human scoring records for offline review."""
import json
from random import SystemRandom
import stat
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from evaluation.protocol import guard_output

RUBRIC_VERSION = "phase-7e-human-v2"


def blind_rows(rows):
    packets, key = [], {}
    for row in rows:
        ident = str(uuid4())
        result = row.get("result", {})
        annotation = row["annotation"]
        packets.append(dict(review_id=ident, rubric_version=RUBRIC_VERSION, question=annotation["question"],
                            answerable=annotation["answerable"], reference_answer=annotation["expected_answer"],
                            gold_evidence=annotation["evidence"], status=row["status"],
                            answer=result.get("answer"), citations=result.get("citations", [])))
        key[ident] = row["correlation"]
    SystemRandom().shuffle(packets)
    return packets, key


class ClaimRating(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim: str = Field(min_length=1)
    coverage: Literal["present", "missing", "contradictory", "unsupported"]
    citation: Literal["supported", "unsupported", "invalid", "unclear", "missing"]
    source: str | None = None
    page: int | None = Field(None, ge=1)
    chunk: int | None = Field(None, ge=0)
    start: int | None = Field(None, ge=0)
    end: int | None = Field(None, ge=1)

    @model_validator(mode="after")
    def validate_coordinates(self):
        if ((self.start is None) != (self.end is None)
                or (self.start is not None and (self.end <= self.start or not self.source or self.page is None))):
            raise ValueError("Invalid claim citation coordinates.")
        return self


class HumanRating(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    review_id: UUID
    supersedes: UUID | None = None
    rubric_version: Literal["phase-7e-human-v2"] = RUBRIC_VERSION
    outcome: Literal["correct_abstention", "unsupported_answer", "unnecessary_abstention",
                     "substantive_answer", "execution_failure", "unscored"]
    correctness: Literal[0, 1, 2] | None
    abstention_explanation: Literal["adequate", "partial", "inadequate", "unscored"] = "unscored"
    claims: list[ClaimRating] = Field(default_factory=list)
    tool_success: Literal["success", "partial", "failure", "unknown"] = "unknown"
    tool_provenance: Literal["supported", "unsupported", "unknown"] = "unknown"
    tool_appropriateness: Literal["appropriate", "mixed", "inappropriate", "unknown"] = "unknown"
    tool_efficiency: Literal["efficient", "redundant", "unknown"] = "unknown"
    tool_recovery: Literal["recovered", "not_recovered", "not_applicable", "unknown"] = "unknown"
    note: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_outcome(self):
        if (self.correctness is None) != (self.outcome in {"execution_failure", "unscored"}):
            raise ValueError("Execution failures and unscored answers must have null correctness.")
        if self.outcome in {"unsupported_answer", "unnecessary_abstention"} and self.correctness != 0:
            raise ValueError("Unsupported answers and unnecessary abstentions score zero.")
        if self.outcome == "correct_abstention" and self.correctness != 2:
            raise ValueError("Correct abstention scores two; explanation is assessed separately.")
        return self


def record_rating(run, rating, packet, *, root=None):
    run = guard_output(run, **({"root": root} if root is not None else {}))
    if (not run.is_dir() or str(rating.review_id) != packet["review_id"]
            or rating.rubric_version != packet["rubric_version"]):
        raise ValueError("Scoring record does not match this private review packet.")
    allowed = {
        "answered": {"substantive_answer"} if packet["answerable"] else {"unsupported_answer"},
        "insufficient_evidence": ({"unnecessary_abstention"} if packet["answerable"]
                                  else {"correct_abstention"}),
    }.get(packet["status"], {"execution_failure"})
    if rating.outcome not in allowed | {"unscored"}:
        raise ValueError("Rating outcome contradicts the recorded answer status or annotation.")
    directory = run / "human-ratings"
    directory.mkdir(exist_ok=True)
    info = directory.lstat()
    if (not stat.S_ISDIR(info.st_mode) or directory.is_symlink()
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Unsafe human scoring directory.")
    if rating.supersedes:
        prior_path = directory / f"{rating.supersedes}.json"
        if (prior_path.is_symlink() or not prior_path.is_file()
                or getattr(prior_path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("Missing or unsafe superseded rating.")
        prior = json.loads(prior_path.read_bytes())
        if prior["review_id"] != str(rating.review_id):
            raise ValueError("Correction refers to a different review.")
    path = directory / f"{rating.event_id}.json"
    with path.open("x", encoding="utf-8") as stream:
        stream.write(rating.model_dump_json(indent=2))
    return path

"""Offline terminal review for the fixed, shuffled development packet."""
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import stat
from uuid import UUID, uuid4

from pydantic import ValidationError

from evaluation.human import ClaimRating, HumanRating, RUBRIC_VERSION, record_rating
from evaluation.protocol import PRIVATE_RUNS, guard_output
from experiments.checkpoint import lock_run

PACKET = PRIVATE_RUNS / "development-blinded-review-48.json"
PACKET_SHA256 = "d2ca074c07093b2b69665d988e849f3c71bd65be9fb1980601d0f5a31dcd88bb"
RUN = PRIVATE_RUNS / "development-human-scoring"
FIELDS = {"review_id", "rubric_version", "question", "answerable", "reference_answer",
          "gold_evidence", "status", "answer", "citations"}


class Pause(Exception):
    pass


def safe_path(path):
    flags = getattr(path.lstat(), "st_file_attributes", 0)
    if path.is_symlink() or flags & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Linked review paths are not permitted.")


def load_packet():
    safe_path(PACKET)
    raw = PACKET.read_bytes()
    if hashlib.sha256(raw).hexdigest() != PACKET_SHA256:
        raise ValueError("Blinded packet checksum differs.")
    packets = json.loads(raw)
    if (len(packets) != 48 or len({UUID(p["review_id"]) for p in packets}) != 48
            or any(set(p) != FIELDS or p["rubric_version"] != RUBRIC_VERSION for p in packets)):
        raise ValueError("Blinded packet identity or rubric differs.")
    return packets


def histories(run, packets):
    expected = {UUID(p["review_id"]) for p in packets}
    dir_path = run / "human-ratings"
    result = defaultdict(list)
    if dir_path.exists() or dir_path.is_symlink():
        safe_path(dir_path)
        for path in sorted(dir_path.glob("*.json")):
            safe_path(path)
            event = HumanRating.model_validate_json(path.read_bytes())
            if path.stem != str(event.event_id) or event.review_id not in expected:
                raise ValueError("Rating event does not belong to this packet.")
            result[event.review_id].append(event)
    return result


def head(events):
    replaced = {event.supersedes for event in events if event.supersedes}
    ids = {event.event_id for event in events}
    current = [event for event in events if event.event_id not in replaced]
    if not replaced <= ids or (events and len(current) != 1):
        raise ValueError("Review history has conflicting or incomplete event links.")
    return current[0] if current else None


def clean(text):
    if text is None:
        return "(none)"
    return "".join(c if c.isprintable() or c in "\n\t" else " " for c in str(text))


def prompt(label):
    value = input(label).strip()
    if value.casefold() == "/pause":
        raise Pause
    return value


def choice(label, options):
    for index, option in enumerate(options, 1):
        print(f"  {index}. {option}")
    while True:
        answer = prompt(label)
        if answer.isascii() and answer.isdecimal() and 1 <= int(answer) <= len(options):
            return options[int(answer) - 1]
        print(f"Enter a number from 1 to {len(options)}, or /pause.")


def evidence(rows, *, gold=False):
    if not rows:
        print("  (none)")
    for item in rows:
        if gold:
            line = f"Source {item['document']} | physical page {item['page']} | [{item['start']},{item['end']})"
            value = item["text"]
        else:
            line = (f"[{item.get('citation_id')}] {item.get('filename')} | physical page {item.get('page_number')} | "
                    f"chunk {item.get('chunk_index')} | [{item.get('char_start')},{item.get('char_end')})")
            value = item.get("excerpt")
        print(clean(line))
        print(clean(value))


def claims(citations):
    ratings = []
    print("Record required claims present, missing or contradictory, and any unsupported material additions.")
    print("For an emitted material claim, verify the passage actually supports it. Use unclear when verification is pending.")
    while claim := prompt("Claim (blank to finish claims): "):
        coverage = choice("Claim coverage: ", ("present", "missing", "contradictory", "unsupported"))
        support = "missing" if coverage == "missing" else choice(
            "Citation support: ", ("supported", "unsupported", "invalid", "unclear", "missing"))
        coordinates = {}
        if citations and coverage != "missing":
            by_id = {str(c["citation_id"]): c for c in citations if c.get("citation_id") is not None}
            if by_id:
                while True:
                    selected = prompt("Linked citation number (blank if none or unavailable): ")
                    if not selected or selected in by_id:
                        break
                    print("Use a displayed citation number or leave it blank.")
                if selected:
                    source = by_id[selected]
                    coordinates = dict(source=source.get("sha256") or source["document_id"],
                        page=source.get("page_number"),chunk=source.get("chunk_index"),
                        start=source.get("char_start"),end=source.get("char_end"))
        ratings.append(ClaimRating(claim=claim, coverage=coverage, citation=support, **coordinates))
    return ratings


def review(packet, *, previous=None, action="Review", history=()):
    print(f"\n{action} {packet['review_id']} | {RUBRIC_VERSION}")
    print("\nQuestion\n" + clean(packet["question"]))
    print("\nApproved reference answer\n" + clean(packet["reference_answer"]))
    print("\nApproved evidence")
    evidence(packet["gold_evidence"], gold=True)
    status = packet["status"]
    print("\nIdentify material claims and qualifiers from the reference before judging the response below.")
    print("\nExecution status:", clean(status))
    print("\nGenerated answer\n" + clean(packet["answer"]))
    print("\nCited evidence")
    evidence(packet["citations"])
    if previous:
        prior = history if action == "Adjudication" else (previous,)
        for event in prior:
            print(f"\nPrior event {event.event_id}: {event.outcome}, correctness {event.correctness}")
            for claim in event.claims:
                print(clean(f"  {claim.claim}: {claim.coverage}, citation {claim.citation}"))
            print(clean(event.note))
    correctness, explanation, claim_rows = None, "unscored", []
    if status not in {"answered", "insufficient_evidence"}:
        print("Execution failure: correctness is null and citation and abstention scores do not apply.")
        outcome = "execution_failure"
    else:
        permitted = ("substantive_answer" if packet["answerable"] else "unsupported_answer") if status == "answered" else (
            "unnecessary_abstention" if packet["answerable"] else "correct_abstention")
        print("Correctness: 2 = correct and materially complete; 1 = partly correct or materially incomplete;")
        print("0 = materially wrong, contradictory or unsupported. Defer if you cannot assess it.")
        outcome = choice("Outcome: ", (permitted, "unscored"))
        if outcome == "substantive_answer":
            correctness = int(choice("Correctness: ", ("0", "1", "2")))
        elif outcome in {"unsupported_answer", "unnecessary_abstention", "correct_abstention"}:
            correctness = 2 if outcome == "correct_abstention" else 0
            print(f"The approved rubric assigns correctness {correctness} to {outcome}.")
        if outcome in {"correct_abstention", "unnecessary_abstention"}:
            explanation = choice("Abstention explanation: ", ("adequate", "partial", "inadequate", "unscored"))
        if outcome in {"substantive_answer", "unsupported_answer"}:
            claim_rows = claims(packet["citations"])

    note = prompt("Reviewer notes (required; include rationale and any defective citation IDs): ")
    while not note:
        note = prompt("Reviewer notes are required: ")
    if previous:
        note = f"{action}: {note}"
    return HumanRating(event_id=uuid4(), review_id=packet["review_id"],
                       supersedes=previous.event_id if previous else None, outcome=outcome,
                       correctness=correctness, abstention_explanation=explanation, claims=claim_rows, note=note)


def record_failures(run, packets):
    history = histories(run, packets)
    for packet in packets:
        if packet["status"] != "failed":
            continue
        events = history[UUID(packet["review_id"])]
        if events:
            if head(events).outcome != "execution_failure":
                raise ValueError("A failed execution already has a conflicting review event.")
            continue
        event = HumanRating(event_id=uuid4(), review_id=packet["review_id"],
                            outcome="execution_failure", correctness=None,
                            note="Recorded from the blinded packet's execution failure status. No answer was scored.")
        record_rating(run, event, packet)
        events.append(event)
    return history


def session(run, packets):
    history = record_failures(run, packets)
    failures = sum(packet["status"] == "failed" for packet in packets)
    packets = [packet for packet in packets if packet["status"] != "failed"]
    while True:
        current = [head(history[UUID(p["review_id"])]) for p in packets]
        counts = Counter(event.outcome if event else "unrecorded" for event in current)
        complete = len(packets) - counts["unrecorded"] - counts["unscored"]
        print(f"\nHuman review {complete}/{len(packets)} complete | {failures} execution failures recorded separately "
              f"| {counts['unscored']} deferred | {counts['unrecorded']} unrecorded.")
        command = prompt("Enter = next | correct N | adjudicate N | status | quit: ").casefold().split()
        if command == ["quit"]:
            return
        if command == ["status"]:
            for index, event in enumerate(current, 1):
                print(f"{index:2}  {event.outcome if event else 'unrecorded'}")
            continue
        if not command:
            index = next((i for i, event in enumerate(current) if not event), None)
            if index is None:
                index = next((i for i, event in enumerate(current) if event.outcome == "unscored"), None)
            if index is None:
                print("Review complete. Use correct or adjudicate to append a revision.")
                continue
            action = "Review"
        elif (len(command)==2 and command[0] in {"correct", "adjudicate"}
              and command[1].isascii() and command[1].isdecimal()
              and 1 <= int(command[1]) <= len(packets)):
            index = int(command[1])-1
            if current[index] is None:
                print("This item has no prior rating. Review it first.")
                continue
            action = "Correction" if command[0] == "correct" else "Adjudication"
        else:
            print("Enter a valid command.")
            continue
        packet = packets[index]
        print(f"\nPacket item {index+1} of {len(packets)}")
        previous = current[index]
        events = history[UUID(packet["review_id"])]
        try:
            event = review(packet, previous=previous, action=action, history=events)
            record_rating(run, event, packet)
        except ValidationError:
            print("Rating did not validate. Nothing was saved. Reopen the item to correct it.")
            continue
        events.append(event)
        print(f"Saved item {index+1}, event {event.event_id}.")


def main():
    packets = load_packet()
    run = guard_output(RUN)
    if (run / ".lock").exists() or (run / ".lock").is_symlink():
        safe_path(run / ".lock")
    print("Local blinded answer review. Type /pause at any prompt to exit. Saved events are retained.")
    print("Tool judgments stay unknown. Keep packet and ratings local; do not open the reviewer keys.")
    try:
        with lock_run(run, resume=True):
            session(run, packets)
    except (Pause, EOFError, KeyboardInterrupt):
        print("\nPaused. Previously saved ratings are preserved; the current unsaved draft is discarded.")


if __name__ == "__main__":
    main()


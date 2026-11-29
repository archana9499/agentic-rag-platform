import json
import math
import os
from contextlib import contextmanager
from threading import RLock


class BudgetExceeded(ValueError):
    pass


def estimate(input_tokens, output_tokens, input_rate, output_rate, count=1):
    values = (input_tokens, output_tokens, input_rate, output_rate, count)
    if any(not math.isfinite(value) or value < 0 for value in values):
        raise ValueError("Budget inputs must be finite and nonnegative.")
    return count * (input_tokens * input_rate + output_tokens * output_rate) / 1_000_000


@contextmanager
def lock_run(output, *, resume):
    output.mkdir(parents=True, exist_ok=resume)
    with (output / ".lock").open("a+b") as file:
        file.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class Checkpoint:
    def __init__(self, path, snapshot, max_spend, *, resume=False):
        self.path = path
        self.max_spend = max_spend
        self.lock = RLock()
        if resume:
            self.data = json.loads(path.read_text(encoding="utf-8"))
            if self.data["snapshot"] != snapshot or self.data.get("max_spend") != max_spend:
                raise ValueError("Checkpoint configuration does not match this run.")
        else:
            self.data = {"snapshot": snapshot, "rows": {}, "history": [], "attempts": [],
                         "reserved_usd": 0.0, "judge_calls": 0, "max_spend": max_spend}
            self.save()

    def save(self):
        temporary = self.path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as file:
            json.dump(self.data, file, ensure_ascii=False, default=str)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(self.path)

    def reserve(self, key, cost, *, judge=False, max_requests=None):
        with self.lock:
            if max_requests is not None and len(self.data["attempts"]) - self.data["judge_calls"] >= max_requests:
                raise BudgetExceeded("Run request limit reached.")
            total = self.data["reserved_usd"] + cost
            if total > self.max_spend + 1e-12:
                raise BudgetExceeded("Run estimate exceeds the allowed spend.")
            self.data["reserved_usd"] = total
            self.data["attempts"].append(key)
            self.data["judge_calls"] += int(judge)
            self.save()

    def complete(self, key, row):
        with self.lock:
            if key in self.data["rows"]:
                self.data["history"].append(self.data["rows"][key])
            self.data["rows"][key] = row
            self.save()

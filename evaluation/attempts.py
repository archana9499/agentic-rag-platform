"""Persistent reservations at a caller-controlled provider attempt boundary."""
import asyncio
from dataclasses import asdict, dataclass
import math

from experiments.checkpoint import BudgetExceeded, estimate

KINDS = {"standard", "agent_initial", "agent_continuation", "judge", "embedding", "other"}


@dataclass(frozen=True)
class ProviderTerms:
    model: str
    input_rate: float
    output_rate: float
    price_source: str
    price_as_of: str
    max_input_tokens: int
    max_output_tokens: int
    temperature_supported: bool

    def __post_init__(self):
        if (not self.model or not self.price_source or not self.price_as_of
                or self.input_rate <= 0 or self.output_rate <= 0
                or self.max_input_tokens < 1 or self.max_output_tokens < 1):
            raise ValueError("Verified nonzero pricing and explicit model bounds are required.")
        estimate(0, 0, self.input_rate, self.output_rate)


class AttemptLedger:
    def __init__(self, checkpoint, terms, *, max_attempts, max_agent_turns,
                 max_retries, concurrency, timeout):
        if (not terms or set(terms) - KINDS or not 1 <= concurrency <= 8
                or min(max_attempts, max_agent_turns) < 1 or max_retries < 0
                or not math.isfinite(timeout) or timeout <= 0
                or not math.isfinite(checkpoint.max_spend) or checkpoint.max_spend <= 0):
            raise ValueError("Explicit provider terms, positive spend, and execution limits required.")
        self.journal = checkpoint
        self.terms = terms
        self.max_attempts, self.max_agent_turns, self.max_retries = max_attempts, max_agent_turns, max_retries
        self.timeout = timeout
        self.semaphore = asyncio.Semaphore(concurrency)
        data = checkpoint.data
        config = dict(terms={k: asdict(v) for k, v in terms.items()}, max_attempts=max_attempts,
                      max_agent_turns=max_agent_turns, max_retries=max_retries,
                      concurrency=concurrency, timeout=timeout, max_spend=checkpoint.max_spend)
        if "provider_controls" not in data:
            if data["attempts"]:
                raise ValueError("Cannot attach provider accounting to an existing mode-only run.")
            data["provider_controls"] = config
            data["provider_attempts"] = {}
            checkpoint.save()
        elif data["provider_controls"] != config:
            raise ValueError("Provider controls changed on resume.")
        self.rows = data["provider_attempts"]
        if any(r["status"] in {"started", "uncertain"} for r in self.rows.values()):
            raise ValueError("Uncertain billing state. Reconcile and obtain explicit replay authorization.")

    def reserve(self, attempt_id, operation, kind, *, input_bound, output_limit, temperature=None,
                retry=0, turn=1):
        if not attempt_id or not operation or kind not in self.terms:
            raise ValueError("Missing attempt identity or verified pricing.")
        terms = self.terms[kind]
        if (not 0 < input_bound <= terms.max_input_tokens
                or not 0 < output_limit <= terms.max_output_tokens
                or (temperature is not None and
                    (not terms.temperature_supported or not 0 <= temperature <= 2))):
            raise ValueError("Unsupported model token or temperature parameters.")
        if (not 0 <= retry <= self.max_retries or not 1 <= turn <= self.max_agent_turns
                or (kind == "agent_initial" and turn != 1)
                or (kind == "agent_continuation" and turn == 1)
                or (kind not in {"agent_initial", "agent_continuation"} and turn != 1)):
            raise BudgetExceeded("Retry or agent turn exceeds the allowed limit.")
        with self.journal.lock:
            if attempt_id in self.rows:
                raise ValueError("Duplicate provider attempt ID.")
            if any(row["status"] == "uncertain" for row in self.rows.values()):
                raise ValueError("Uncertain billing state. Further attempts are blocked.")
            prior = [r for r in self.rows.values() if r["operation"] == operation and r["turn"] == turn]
            if any(r["status"] != "known_failed" or r["kind"] != kind for r in prior) or len(prior) != retry:
                raise ValueError("Attempt cannot replay an incomplete or already successful operation.")
            if kind == "agent_continuation" and not any(
                    r["operation"] == operation and r["turn"] == turn - 1 and r["status"] == "completed"
                    for r in self.rows.values()):
                raise ValueError("Agent continuation lacks a completed preceding turn.")
            if len(self.rows) >= self.max_attempts:
                raise BudgetExceeded("Outbound provider attempt limit reached.")
            cost = estimate(input_bound, output_limit, terms.input_rate, terms.output_rate)
            total = self.journal.data["reserved_usd"] + cost
            if total > self.journal.max_spend:
                raise BudgetExceeded("Provider reservation exceeds the spend estimate cap.")
            self.rows[attempt_id] = dict(operation=operation, kind=kind, model=terms.model,
                                         turn=turn, retry=retry, reserved_usd=cost, status="started", usage=None)
            self.journal.data["reserved_usd"] = total
            self.journal.save()

    def finish(self, attempt_id, status, usage=None):
        if status not in {"completed", "known_failed", "uncertain"}:
            raise ValueError("Invalid provider attempt outcome.")
        if usage is not None and (set(usage) != {"input_tokens", "output_tokens"}
                                  or any(type(n) is not int or n < 0 for n in usage.values())):
            raise ValueError("Invalid provider usage counters.")
        with self.journal.lock:
            row = self.rows[attempt_id]
            if row["status"] != "started":
                raise ValueError("Attempt already finalized.")
            row.update(status=status, usage=usage)
            self.journal.save()

    async def invoke(self, callback, attempt_id, operation, kind, **limits):
        """Mockable timed boundary; errors after dispatch are conservatively uncertain."""
        async with self.semaphore:
            self.reserve(attempt_id, operation, kind, **limits)
            try:
                result, usage = await asyncio.wait_for(callback(), self.timeout)
                self.finish(attempt_id, "completed", usage)
            except BaseException:
                if self.rows[attempt_id]["status"] == "started":
                    self.finish(attempt_id, "uncertain")
                raise
            return result

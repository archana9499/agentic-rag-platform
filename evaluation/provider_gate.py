"""Offline evaluation transport gate. No production network delegate is enabled."""
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
from time import time
from uuid import uuid4

import httpx

SCOPES = {"synthetic", "development", "held-out"}
FIELDS = {"model", "input", "instructions", "text", "tools", "tool_choice", "parallel_tool_calls",
          "max_output_tokens", "store", "truncation", "stream", "temperature", "include"}
MODES = {"standard", "agent"}


class Denied(RuntimeError):
    pass


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class Terms:
    model: str
    pricing_sha256: str
    input_rate: int  # microdollars per million tokens, giving picodollars per token
    output_rate: int
    pricing_verified: bool
    pricing_expires: int
    bytes_overhead: int
    bound_verified: bool


@dataclass(frozen=True)
class Plan:
    scope: str
    run: str
    budget_group: str
    model: str
    max_output: int
    request_cost: int
    question_cost: int
    scope_cost: int
    total_cost: int
    max_attempts: int
    max_question_mode_attempts: int
    max_turns: int
    max_retries: int
    max_tools: int
    max_seconds: int
    request_seconds: int
    # Exact serialized request bodies for synthetic fixtures, both initial and continuation.
    fixture_digests: tuple[str, ...]
    configuration_sha256: str
    terms_sha256: str


@dataclass(frozen=True)
class Grant:
    reference: str
    scope: str
    plan_sha256: str
    expires: int
    approved: bool
    independent_safeguard_verified: bool


@dataclass(frozen=True)
class Attempt:
    question: str
    mode: str
    turn: int = 1
    retry: int = 0
    tool_calls: int = 0


class Journal:
    def __init__(self, path: Path):
        self.path = path
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS budget_groups (id TEXT PRIMARY KEY, maximum INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, plan TEXT NOT NULL, start REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS attempts (
                    id TEXT PRIMARY KEY, run TEXT, budget_group TEXT, scope TEXT, question TEXT, mode TEXT,
                    turn INTEGER, retry INTEGER, model TEXT, fingerprint TEXT, approval TEXT, reserved INTEGER,
                    started REAL, remaining INTEGER, UNIQUE(run,question,mode,turn,retry)
                );
                CREATE TABLE IF NOT EXISTS completions (
                    id TEXT PRIMARY KEY REFERENCES attempts(id), status TEXT, finished REAL,
                    input_tokens INTEGER, output_tokens INTEGER, cost INTEGER, provider_id TEXT
                );
            """)

    def connect(self):
        from contextlib import closing
        from contextlib import contextmanager

        @contextmanager
        def transaction():
            with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("BEGIN IMMEDIATE")
                yield db
        return transaction()

    def reserve(self, plan, grant, attempt, body_sha, maximum):
        now = time()
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO budget_groups VALUES (?,?)", (plan.budget_group, plan.total_cost))
            if db.execute("SELECT maximum FROM budget_groups WHERE id=?", (plan.budget_group,)).fetchone()[0] != plan.total_cost:
                raise Denied("aggregate cap changed")
            lock = digest({"plan": asdict(plan), "grant": asdict(grant)})
            db.execute("INSERT OR IGNORE INTO runs VALUES (?,?,?)", (plan.run, lock, now))
            saved, started = db.execute("SELECT plan,start FROM runs WHERE id=?", (plan.run,)).fetchone()
            if saved != lock or now >= min(grant.expires, started + plan.max_seconds):
                raise Denied("immutable plan changed or execution expired")
            if db.execute("""SELECT 1 FROM attempts a LEFT JOIN completions c ON a.id=c.id
                             WHERE budget_group=? AND (c.id IS NULL OR c.status IN ('uncertain','overrun'))""",
                          (plan.budget_group,)).fetchone():
                raise Denied("pending, uncertain or excess usage requires reconciliation")
            rows = db.execute("""SELECT a.run,a.scope,a.question,a.mode,a.turn,a.retry,a.reserved,c.cost,c.status
                                 FROM attempts a LEFT JOIN completions c ON a.id=c.id WHERE budget_group=?""",
                              (plan.budget_group,)).fetchall()
            in_run = [row for row in rows if row[0] == plan.run]
            in_question = [row for row in in_run if row[2] == attempt.question]
            in_mode = [row for row in in_question if row[3] == attempt.mode]
            previous = [r for r in in_mode if r[4] == attempt.turn]
            if (len(in_run) >= plan.max_attempts or len(in_mode) >= plan.max_question_mode_attempts
                    or len(previous) != attempt.retry
                    or any(r[-1] != "failed_with_usage" for r in previous)
                    or (attempt.turn > 1 and not any(r[4] == attempt.turn - 1 and r[-1] == "completed" for r in in_mode))):
                raise Denied("attempt or sequence limit")
            charged = lambda records: sum(row[6] if row[7] is None else row[7] for row in records)
            ceilings = (plan.request_cost, plan.question_cost - charged(in_question),
                        plan.scope_cost - charged([row for row in rows if row[1] == plan.scope]),
                        plan.total_cost - charged(rows))
            if maximum > min(ceilings):
                raise Denied("budget exceeded")
            ident = uuid4().hex
            db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (ident, plan.run, plan.budget_group, plan.scope, attempt.question, attempt.mode,
                        attempt.turn, attempt.retry, plan.model, body_sha, grant.reference, maximum,
                        now, min(ceilings)-maximum))
            return ident, min(grant.expires, started + plan.max_seconds, now + plan.request_seconds)

    def finish(self, event, status, usage=None, cost=None, provider_id=None):
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM attempts WHERE id=?", (event,)).fetchone():
                raise Denied("unknown attempt")
            try:
                db.execute("INSERT INTO completions VALUES (?,?,?,?,?,?,?)",
                           (event, status, time(), *(usage or (None, None)), cost, provider_id))
            except sqlite3.IntegrityError as exc:
                raise Denied("duplicate reconciliation") from exc


class OfflineTransport(httpx.BaseTransport):
    """Sync wire boundary for deterministic SDK mock tests; never sends on a socket."""

    def __init__(self, delegate, journal, plan, grant, terms, attempt):
        if not isinstance(delegate, httpx.MockTransport):
            raise Denied("real transport is disabled pending a separate reviewed integration")
        self._bind(delegate, journal, plan, grant, terms, attempt)

    def _bind(self, delegate, journal, plan, grant, terms, attempt):
        self.delegate, self.journal, self.plan = delegate, journal, plan
        self.grant, self.terms, self.attempt = grant, terms, attempt

    def body_bound(self, request, raw):
        if hashlib.sha256(raw).hexdigest() not in self.plan.fixture_digests:
            raise Denied("unapproved fixture bytes")
        return len(raw) + self.terms.bytes_overhead

    def response_models(self):
        return {self.plan.model}

    def permits_scope(self, attempt):
        return self.plan.scope == "synthetic" and attempt.question.startswith("fixture-")

    def begin(self, request):
        p, g, t, a = self.plan, self.grant, self.terms, self.attempt
        now = time()
        if (not g or not g.approved or not g.independent_safeguard_verified or not g.reference
                or now >= g.expires or g.scope != p.scope or g.plan_sha256 != digest(asdict(p))
                or p.scope not in SCOPES or not p.configuration_sha256):
            raise Denied("authorization or independent safeguard missing or mismatched")
        if (not t or not t.pricing_verified or not t.bound_verified or not t.pricing_sha256
                or digest(asdict(t)) != p.terms_sha256
                or now >= t.pricing_expires or t.model != p.model
                or any(type(v) is not int or v <= 0 for v in (t.input_rate,t.output_rate))
                or type(t.bytes_overhead) is not int or t.bytes_overhead < 0):
            raise Denied("pricing or serialized-input bound unverified")
        if (any(type(v) is not int or v <= 0 for v in (p.max_output,p.request_cost,p.question_cost,
                p.scope_cost,p.total_cost,p.max_attempts,p.max_question_mode_attempts,p.max_turns,
                p.max_seconds,p.request_seconds)) or min(p.max_retries,p.max_tools)<0
                or a.mode not in MODES or not a.question or not 1 <= a.turn <= p.max_turns
                or not 0 <= a.retry <= p.max_retries or not 0 <= a.tool_calls <= p.max_tools
                or (a.mode=="standard" and (a.turn != 1 or a.tool_calls))):
            raise Denied("invalid execution limits")
        if request.method != "POST" or str(request.url) != "https://api.openai.com/v1/responses":
            raise Denied("unexpected destination or endpoint")
        raw = request.read()
        body_sha = hashlib.sha256(raw).hexdigest()
        try:
            body = json.loads(raw)
        except ValueError as exc:
            raise Denied("malformed request") from exc
        if (not isinstance(body, dict) or set(body) - FIELDS or body.get("model") != p.model
                or body.get("store") is not False or body.get("truncation") != "disabled"
                or body.get("stream", False) is not False or "temperature" in body
                or type(body.get("max_output_tokens")) is not int or body["max_output_tokens"] != p.max_output
                or not isinstance(body.get("tools", []), list)
                or any(not isinstance(tool, dict) or tool.get("type") != "function" for tool in body.get("tools", []))):
            raise Denied("unsupported wire parameters")
        if not self.permits_scope(a):
            raise Denied("unapproved synthetic content or disabled benchmark wire path")
        input_bound = self.body_bound(request, raw)
        maximum = input_bound*t.input_rate + p.max_output*t.output_rate
        event, deadline = self.journal.reserve(p, g, a, body_sha, maximum)
        remaining = deadline - time()
        if remaining <= 0:
            self.journal.finish(event, "uncertain")
            raise Denied("execution expired before dispatch")
        request.extensions["timeout"] = dict.fromkeys(("connect","read","write","pool"), remaining)
        return event, input_bound, maximum, deadline

    def reconcile(self, event, input_bound, maximum, response, deadline):
        t, p = self.terms, self.plan
        if response.is_redirect or time() > deadline:
            self.journal.finish(event, "uncertain")
            raise Denied("redirect or request deadline")
        try:
            parsed = response.json()
            if parsed.get("model") not in self.response_models() or parsed.get("status") not in {"completed", "failed", "incomplete"}:
                raise ValueError("unverified response")
            usage = parsed["usage"]
            counts = (usage["input_tokens"], usage["output_tokens"])
            if any(type(n) is not int or n < 0 for n in counts):
                raise ValueError("invalid usage")
        except (ValueError, KeyError, TypeError, AttributeError):
            self.journal.finish(event, "uncertain")
            raise Denied("unresolved provider usage") from None
        cost = counts[0]*t.input_rate + counts[1]*t.output_rate
        excess = cost > maximum or counts[0] > input_bound or counts[1] > p.max_output
        provider_id = response.headers.get("x-request-id")
        if not provider_id or len(provider_id)>128 or not provider_id.replace("_","").replace("-","").isalnum():
            provider_id = None
        status = "overrun" if excess else ("completed" if response.is_success and parsed["status"] == "completed"
                                          else "failed_with_usage")
        self.journal.finish(event, status, counts, cost, provider_id)
        if excess:
            raise Denied("observed usage exceeds reservation controls")
        return response

    def handle_request(self, request):
        event, bound, maximum, deadline = self.begin(request)
        try:
            response = self.delegate.handle_request(request)
            response.read()
        except BaseException:
            self.journal.finish(event, "uncertain")
            raise
        return self.reconcile(event, bound, maximum, response, deadline)


class OfflineAsyncTransport(OfflineTransport, httpx.AsyncBaseTransport):
    async def handle_async_request(self, request):
        import asyncio

        event, bound, maximum, deadline = self.begin(request)
        try:
            async with asyncio.timeout(max(0, deadline - time())):
                response = await self.delegate.handle_async_request(request)
                await response.aread()
        except BaseException:
            self.journal.finish(event, "uncertain")
            raise
        return self.reconcile(event, bound, maximum, response, deadline)


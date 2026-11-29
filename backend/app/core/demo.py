"""Anonymous portfolio workspaces and durable usage admission."""
import hashlib
import logging
import secrets
import sqlite3
from collections import Counter
from datetime import UTC, datetime
from io import BytesIO
from threading import Lock
from time import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from app.chat.application import execute_application
from app.chat.llm import ChatError
from app.core.luna import Allowance, MODEL, active_allowance, reservation
from app.retrieval.embeddings import EmbeddingError
from app.retrieval.service import RetrievalError
from app.retrieval.vectors import QDRANT_HTTP_TIMEOUT_SECONDS, VectorError

COOKIE = "aurora_workspace"
SAMPLES = "shared"
logger = logging.getLogger(__name__)


def demo_settings(settings):
    origin = urlsplit(settings.demo_origin or "")
    if (origin.scheme != "https" and not (origin.scheme == "http" and origin.hostname in {"localhost", "127.0.0.1"})
            or not origin.netloc or origin.path or origin.query or origin.fragment or origin.username):
        raise ValueError("Set APP_DEMO_ORIGIN to the exact public HTTPS origin or a local test origin.")
    if settings.demo_live_ai and (settings.llm_model != MODEL or not settings.openai_api_key):
        raise ValueError("Live demo AI requires a private key and the governed Luna model.")
    return settings.model_copy(update={
        "storage_dir": settings.storage_dir / "public-demo-v1", "qdrant_collection": "aurora_public_demo_v1",
        "max_upload_bytes": min(settings.max_upload_bytes, 5 * 1024 * 1024), "max_pdf_pages": 20,
        "experiment_index": None, "cors_origins": [], "langfuse_enabled": False,
        "openai_api_key": settings.openai_api_key if settings.demo_live_ai else None,
        "llm_retries": 0, "llm_max_output_tokens": min(700, settings.llm_max_output_tokens),
        "llm_timeout_seconds": min(20, settings.llm_timeout_seconds),
        "agent_max_turns": min(2, settings.agent_max_turns),
        "agent_max_tool_calls": min(3, settings.agent_max_tool_calls),
        # Allow one slow Qdrant operation to finish, plus a short MCP overhead margin.
        # Preserve deliberately configured deadlines and the separate overall agent cap.
        "agent_tool_timeout_seconds": (settings.agent_tool_timeout_seconds
                                       if "agent_tool_timeout_seconds" in settings.model_fields_set
                                       else QDRANT_HTTP_TIMEOUT_SECONDS + 1),
        "agent_timeout_seconds": min(50, settings.agent_timeout_seconds),
        "chat_context_tokens": min(6000, settings.chat_context_tokens), "chat_top_k": min(5, settings.chat_top_k),
    })


class Demo:
    def __init__(self, settings, documents, retrieval):
        self.settings = settings
        self.documents = documents
        self.store = documents.store
        self.retrieval = retrieval
        self.gate = Lock()
        self.mutation = Lock()
        self.ai = Lock()
        self.active = Counter()

    def initialize(self):
        with self.store.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS demo_sessions (id TEXT PRIMARY KEY, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS demo_usage (
                    id TEXT PRIMARY KEY, day TEXT NOT NULL, owner TEXT NOT NULL,
                    ip TEXT NOT NULL, reserved INTEGER NOT NULL, actual INTEGER,
                    workflows INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS demo_usage_day ON demo_usage(day);
            """)
            if "workflows" not in {row["name"] for row in db.execute("PRAGMA table_info(demo_usage)")}:
                db.execute("ALTER TABLE demo_usage ADD COLUMN workflows INTEGER NOT NULL DEFAULT 1")
            # Recover only generated staging artifacts in this dedicated demo directory.
            known = {row[0] for row in db.execute("SELECT id FROM documents")}
            for path in self.store.uploads.iterdir():
                try:
                    UUID(path.stem)
                except ValueError:
                    continue
                if path.suffix == ".deleting" and path.stem in known:
                    path.replace(path.with_suffix(".pdf"))
                elif path.suffix in {".part", ".deleting"} or (path.suffix == ".pdf" and path.stem not in known):
                    path.unlink()
        self.cleanup()

    def seed(self):
        import pymupdf

        ids = self.owned(SAMPLES)
        if not ids:
            with pymupdf.open() as pdf:
                pages = [
                    ("Aurora Community Garden", "The trial garden has twelve raised beds. Watering begins at 7 a.m. "
                     "The north gate closes at 6 p.m."),
                    ("Seed lending", "Members may borrow up to four seed packets. Borrowers should return seeds "
                     "from the next harvest where possible. The seed desk opens on Saturdays."),
                ]
                for title, content in pages:
                    page = pdf.new_page()
                    page.insert_text((72, 72), title, fontsize=17)
                    page.insert_textbox(pymupdf.Rect(72, 110, 520, 240), content, fontsize=12)
                document = self.documents.upload(BytesIO(pdf.tobytes()), "Aurora garden guide (sample).pdf", None, owner=SAMPLES)
                ids = {UUID(document["id"])}
        for document_id in ids:
            self.retrieval.index(document_id)
        # A healthy persisted index skips encoding during startup. Make sure the
        # first visitor's MCP tool deadline never includes loading the model.
        if self.retrieval.embeddings.model is None:
            self.retrieval.embeddings.encode(["Aurora Community Garden"])

    def owned(self, owner):
        with self.store.connect() as db:
            return {UUID(row[0]) for row in db.execute("SELECT document_id FROM demo_owners WHERE owner = ?", (owner,))}

    def scope(self, owner, requested=None):
        allowed = self.owned(owner) | self.owned(SAMPLES)
        if requested is not None:
            allowed.intersection_update(requested)
        return sorted(allowed)

    def require(self, owner, document_id, *, write=False):
        allowed = self.owned(owner) if write else self.scope(owner)
        if document_id not in allowed:
            raise HTTPException(404, "This document is unavailable in your workspace.")

    def clean_owner(self, owner):
        for document in self.owned(owner):
            try:
                self.retrieval.delete(document)
            except (VectorError, RetrievalError, OSError, sqlite3.Error):
                return False
        with self.store.connect() as db:
            db.execute("DELETE FROM demo_sessions WHERE id = ?", (owner,))
        return True

    def cleanup(self):
        day = datetime.now(UTC).date().isoformat()
        with self.gate:
            with self.store.connect() as db:
                expired = [row[0] for row in db.execute("SELECT id FROM demo_sessions WHERE expires <= ?", (time(),))]
                db.execute("DELETE FROM demo_usage WHERE day < ?", (day,))
            eligible = [owner for owner in expired if not self.active[owner]]
        for owner in eligible:
            self.clean_owner(owner)

    def begin(self, token):
        with self.gate, self.store.connect() as db:
            now = time()
            owner = hashlib.sha256(token.encode()).hexdigest() if token and len(token) == 43 else None
            if owner and db.execute("SELECT 1 FROM demo_sessions WHERE id = ? AND expires > ?", (owner, now)).fetchone():
                self.active[owner] += 1
                return owner, None
            if db.execute("SELECT count(*) FROM demo_sessions").fetchone()[0] >= self.settings.demo_session_limit:
                raise HTTPException(429, "Temporary workspaces are full. Please try again later.")
            token = secrets.token_urlsafe(32)
            owner = hashlib.sha256(token.encode()).hexdigest()
            db.execute("INSERT INTO demo_sessions VALUES (?, ?)", (owner, now + self.settings.demo_ttl_seconds))
            self.active[owner] += 1
            return owner, token

    def end(self, owner):
        with self.gate:
            self.active[owner] -= 1
            if not self.active[owner]:
                del self.active[owner]

    async def middleware(self, request, call_next):
        path = request.url.path
        protected = path == "/documents" or path.startswith(("/documents/", "/api/"))
        if not protected:
            response = await call_next(request)
        else:
            if request.method not in {"GET", "HEAD"} and request.headers.get("origin") != self.settings.demo_origin:
                return JSONResponse({"detail": "Use the public demo from its own browser origin."}, 403)
            try:
                owner, token = self.begin(request.cookies.get(COOKIE))
            except HTTPException as error:
                return JSONResponse({"detail": error.detail}, error.status_code)
            request.state.demo_owner = owner
            try:
                response = await call_next(request)
            finally:
                self.end(owner)
            if token:
                response.set_cookie(COOKIE, token, max_age=self.settings.demo_ttl_seconds, httponly=True,
                                    secure=self.settings.demo_origin.startswith("https://"), samesite="strict")
            response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; style-src 'self' 'unsafe-inline'"
        return response

    def upload(self, owner, stream, filename, size):
        if not self.mutation.acquire(blocking=False):
            raise HTTPException(429, "The demo is processing a PDF. Please try again shortly.")
        try:
            with self.store.connect() as db:
                count = db.execute("SELECT count(*) FROM demo_owners WHERE owner = ?", (owner,)).fetchone()[0]
            if count >= 3:
                raise HTTPException(429, "This temporary workspace allows three PDFs. Delete one to upload another.")
            return self.documents.upload(stream, filename, size, owner=owner)
        finally:
            self.mutation.release()

    def reserve(self, owner, ip, answers, rewrites=0, workflows=1):
        day = datetime.now(UTC).date().isoformat()
        amount = reservation(answers, rewrites, self.settings.llm_max_output_tokens)
        attempt = uuid4().hex
        ceiling = int(self.settings.demo_daily_budget_usd * 1_000_000_000)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            daily, unresolved, own, network = db.execute("""
                SELECT COALESCE(SUM(COALESCE(actual,reserved)),0),
                       COUNT(*) FILTER (WHERE actual IS NULL),
                       COALESCE(SUM(workflows) FILTER (WHERE owner = ?),0),
                       COALESCE(SUM(workflows) FILTER (WHERE ip = ?),0)
                FROM demo_usage WHERE day = ?
            """, (owner, ip, day)).fetchone()
            reasons = []
            if unresolved:
                reasons.append("unresolved_usage")
            if daily + amount > ceiling:
                reasons.append("daily_budget")
            if own + workflows > self.settings.demo_session_ai_limit:
                reasons.append("visitor_limit")
            if network + workflows > self.settings.demo_ip_ai_limit:
                reasons.append("network_limit")
            if reasons:
                logger.warning("Demo admission denied reasons=%s", ",".join(reasons))
                if unresolved:
                    code = "demo_usage_pending"
                    message = ("AI is paused while earlier usage is being verified. Try again after the "
                               "usage is resolved or after midnight UTC.")
                elif "daily_budget" in reasons:
                    code = "demo_daily_budget"
                    message = ("There is too little left in today's shared AI budget for this request. "
                               "The budget renews at midnight UTC.")
                elif "visitor_limit" in reasons:
                    code = "demo_visitor_limit"
                    message = ("This workspace has too few AI workflows left for this request. "
                               f"Its allowance of {self.settings.demo_session_ai_limit} workflows renews "
                               "at midnight UTC. Comparison uses two workflows.")
                else:
                    code = "demo_network_limit"
                    message = ("This network has too little AI allowance left for this request. "
                               "The network allowance renews at midnight UTC.")
                raise ChatError(429, code, message + " Search and Evaluation are still available.")
            db.execute("INSERT INTO demo_usage VALUES (?,?,?,?,?,NULL,?)", (attempt, day, owner, ip, amount, workflows))
        return attempt

    def reconcile(self, attempt, estimate):
        if estimate is not None:
            with self.store.connect() as db:
                actual = round(estimate * 1_000_000_000)
                changed = db.execute(
                    "UPDATE demo_usage SET actual = ? WHERE id = ? AND actual IS NULL AND reserved >= ?",
                    (actual, attempt, actual),
                ).rowcount
                if changed != 1:
                    logger.warning("Demo usage reconciliation did not update an open reservation")

    async def answer(self, request, mode, body):
        return (await self.workflows(request, (mode,), body))[mode]

    async def workflows(self, request, modes, body):
        if not self.settings.demo_live_ai:
            raise ChatError(503, "demo_ai_disabled", "Live AI is paused for this demo. Search and Evaluation are available.")
        if len(body.question) > 1000 or len(body.history) > 2:
            raise ChatError(422, "demo_input_limit", "Use a shorter question. The demo keeps up to two prior turns.")
        if not self.ai.acquire(blocking=False):
            raise ChatError(429, "demo_busy", "The demo is answering another question. Please try again shortly.")
        try:
            owner = request.state.demo_owner
            ip = request.client.host if request.client else "unknown"
            # Do not trust arbitrary client-supplied forwarded headers.
            ip_key = hashlib.sha256(ip.encode()).hexdigest()
            capacities = {mode: self.settings.agent_max_turns if mode == "agent" else 1 for mode in modes}
            rewrites = int(bool(body.history))
            ticket = self.reserve(owner, ip_key, sum(capacities.values()), rewrites, len(modes))
            scoped = body.model_copy(update={
                "document_ids": self.scope(owner, body.document_ids),
                "top_k": min(body.top_k or 5, 5), "score_threshold": self.settings.chat_score_threshold,
            })
            results = {}
            total = 0
            for mode in modes:
                allowance = Allowance(capacities[mode], rewrites)
                token = active_allowance.set(allowance)
                try:
                    result, status = await execute_application(mode, request.app.state, scoped)
                    if status >= 400:
                        error = result.get("error") or {}
                        raise ChatError(503, error.get("code", "demo_provider"), "Workflow failed.")
                    if allowance.uncertain:
                        raise ChatError(503, "demo_provider", "The demo could not complete this answer. Search is still available.")
                    results[mode] = (result, status)
                except (ChatError, RetrievalError, VectorError, EmbeddingError) as error:
                    logger.warning("Demo workflow failed mode=%s code=%s usage=%s scoped_documents=%d",
                                   mode, getattr(error, "code", type(error).__name__),
                                   "uncertain" if allowance.uncertain else "known", len(scoped.document_ids))
                    results[mode] = ({"detail": "The demo could not complete this answer. Search is still available."}, 503)
                finally:
                    active_allowance.reset(token)
                if allowance.cost is None:
                    break
                total += allowance.cost
            else:
                self.reconcile(ticket, total / 1_000_000_000)
            for mode in modes:
                results.setdefault(mode, ({"detail": "Skipped because prior provider usage could not be verified."}, 503))
            return results
        except sqlite3.Error:
            raise ChatError(503, "demo_usage_unavailable", "The demo AI allowance is temporarily unavailable.") from None
        finally:
            self.ai.release()


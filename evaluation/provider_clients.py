"""Evaluation SDK clients with a shared, offline-only dispatch policy."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
from time import time

import httpx
import openai

from evaluation.provider_gate import Denied, Grant, OfflineAsyncTransport, OfflineTransport, digest


def load_mock_grant(path: Path, trusted_sha256: str, plan) -> Grant:
    """The expected digest must come from a separately trusted review record."""
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != trusted_sha256:
        raise Denied("review record checksum differs")
    try:
        record = json.loads(raw)
        if set(record) != {"kind", "grant"} or record["kind"] != "OFFLINE_TEST_GRANT":
            raise Denied("only offline test grants are recognized")
        grant = Grant(**record["grant"])
    except (ValueError, KeyError, TypeError) as exc:
        raise Denied("invalid review record") from exc
    if (grant.approved is not True or grant.independent_safeguard_verified is not True
            or type(grant.expires) is not int or grant.expires <= time()
            or not isinstance(grant.reference, str) or not grant.reference
            or grant.scope != plan.scope or grant.plan_sha256 != digest(asdict(plan))):
        raise Denied("review record does not authorize this plan")
    return grant


class MockProviderClients:
    """No raw client, environment key, external telemetry or fallback is constructed."""

    def __init__(self, delegate, journal, plan, grant, terms):
        if type(delegate) is not httpx.MockTransport or plan.scope != "synthetic":
            raise Denied("only synthetic mock SDK clients are available")
        current = ContextVar("evaluation_provider_attempt", default=None)
        self._current = current

        def create(mode, wrapper):
            attempt = current.get()
            if attempt is None or attempt.mode != mode:
                raise Denied("SDK request lacks a matching evaluation attempt")
            return wrapper(delegate, journal, plan, grant, terms, attempt)

        class Sync(httpx.BaseTransport):
            def handle_request(self, request):
                return create("standard", OfflineTransport).handle_request(request)

        class Async(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                return await create("agent", OfflineAsyncTransport).handle_async_request(request)

        common = dict(api_key="offline-mock", base_url="https://api.openai.com/v1", max_retries=0)
        self.standard = openai.OpenAI(**common, http_client=httpx.Client(
            transport=Sync(), trust_env=False, follow_redirects=False))
        self.agent = openai.AsyncOpenAI(**common, http_client=httpx.AsyncClient(
            transport=Async(), trust_env=False, follow_redirects=False))

    @contextmanager
    def attempt(self, attempt):
        token = self._current.set(attempt)
        try:
            yield
        finally:
            self._current.reset(token)

    async def close(self):
        self.standard.close()
        await self.agent.close()

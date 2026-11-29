import inspect
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from time import perf_counter
from uuid import uuid4

active = ContextVar("chat_observability", default=None)


def token_counts(usage):
    """Return provider-reported counters, preserving the distinction between zero and missing."""
    names = ("input_tokens", "output_tokens")
    counts = {name: (usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None))
              for name in names}
    if all(type(value) is int and value >= 0 for value in counts.values()):
        return counts
    return None


class Observability:
    def __init__(self, settings, client=None):
        self.client = client
        if client is None and settings.langfuse_enabled and settings.langfuse_public_key and settings.langfuse_secret_key:
            try:
                from langfuse import Langfuse
                from opentelemetry.sdk.trace import TracerProvider

                self.client = Langfuse(
                    public_key=settings.langfuse_public_key,
                    secret_key=settings.langfuse_secret_key.get_secret_value(),
                    base_url=settings.langfuse_base_url,
                    timeout=3,
                    tracer_provider=TracerProvider(),
                )
            except Exception:
                pass

    @contextmanager
    def span(self, name, metadata=None):
        manager = observation = None
        started = perf_counter()
        status = "ok"
        if self.client is not None:
            try:
                manager = self.client.start_as_current_observation(name=name, metadata=metadata or {})
                observation = manager.__enter__()
            except Exception:
                manager = None
        try:
            yield observation
        except BaseException:
            status = "error"
            raise
        finally:
            if manager is not None:
                self.update(observation, status=status, latency_ms=(perf_counter() - started) * 1000)
                try:
                    manager.__exit__(None, None, None)
                except Exception:
                    pass

    @staticmethod
    def update(observation, **metadata):
        if observation is not None:
            try:
                observation.update(metadata=metadata)
            except Exception:
                pass

    @contextmanager
    def request(self, mode, *, model, prompt_version, top_k, threshold):
        request_id = uuid4().hex
        token = active.set(self)
        try:
            with self.span("chat.request", {
                "request_id": request_id, "mode": mode, "model": model,
                "prompt_version": prompt_version, "top_k": top_k, "score_threshold": threshold,
            }) as observation:
                yield request_id, getattr(observation, "trace_id", None), observation
        finally:
            active.reset(token)

    def score(self, trace_id, name, value, *, experiment_id, dataset_version, judge_model):
        if self.client is not None and trace_id and value is not None:
            try:
                self.client.create_score(
                    trace_id=trace_id, name=name, value=value,
                    metadata={
                        "experiment_id": experiment_id, "dataset_version": dataset_version,
                        "evaluation_model": judge_model,
                    },
                )
            except Exception:
                pass

    def flush(self):
        if self.client is not None:
            try:
                self.client.flush()
            except Exception:
                pass


@contextmanager
def span(name, **metadata):
    service = active.get()
    if service is None:
        yield None
    else:
        with service.span(name, metadata) as observation:
            yield observation


def traced(name, *, generation=False):
    # Deliberately ignore function arguments, outputs and exception messages.
    def decorate(function):
        if inspect.iscoroutinefunction(function):
            @wraps(function)
            async def run(*args, **kwargs):
                with span(name) as observation:
                    result = await function(*args, **kwargs)
                    if generation:
                        usage = token_counts(getattr(result, "usage", None))
                        if usage:
                            Observability.update(observation, **usage)
                    return result
        else:
            @wraps(function)
            def run(*args, **kwargs):
                with span(name) as observation:
                    result = function(*args, **kwargs)
                    if generation:
                        usage = token_counts(getattr(result, "token_usage", None))
                        if usage:
                            Observability.update(observation, **usage)
                    return result
        return run
    return decorate

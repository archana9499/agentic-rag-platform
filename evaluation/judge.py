from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from time import sleep

import openai

from app.core.observability import token_counts

_calls = ContextVar("judge_usage", default=None)


@contextmanager
def capture_usage():
    calls = []
    token = _calls.set(calls)
    try:
        yield calls
    finally:
        _calls.reset(token)


def summarize_usage(calls):
    reported = [call for call in calls if call is not None]
    return {
        "calls": len(calls), "calls_with_usage": len(reported),
        "reported_tokens": ({key: sum(call[key] for call in reported)
                             for key in ("input_tokens", "output_tokens")} if reported else None),
    }


class TransientJudgeError(Exception):
    pass


class JudgeBudgetExceeded(Exception):
    pass


def build_judge(key, name, call_limit, output_tokens, timeout, input_bytes=120000,
                reserve=None, prior_calls=0):
    from deepeval.models import DeepEvalBaseLLM

    class Judge(DeepEvalBaseLLM):
        def __init__(self):
            self.client = openai.OpenAI(api_key=key, timeout=timeout, max_retries=0)
            self.lock = Lock()
            self.calls = prior_calls
            super().__init__(name)

        def load_model(self):
            return self.client

        def generate(self, prompt, schema=None):
            if len(prompt.encode()) > input_bytes:
                raise JudgeBudgetExceeded("Judge input exceeds its byte limit.")
            with self.lock:
                if self.calls >= call_limit:
                    raise JudgeBudgetExceeded("Judge reached the run call limit.")
                if reserve:
                    reserve()
                self.calls += 1
            calls = _calls.get()
            if calls is not None:
                index = len(calls)
                calls.append(None)
            options = {"model": name, "input": prompt, "max_output_tokens": output_tokens, "store": False}
            try:
                if schema is not None:
                    result = self.client.responses.parse(**options, text_format=schema)
                    if calls is not None:
                        calls[index] = token_counts(getattr(result, "usage", None))
                    if result.output_parsed is None:
                        raise ValueError("Judge returned no structured output.")
                    return result.output_parsed
                result = self.client.responses.create(**options)
                if calls is not None:
                    calls[index] = token_counts(getattr(result, "usage", None))
                if result.status != "completed" or not result.output_text:
                    raise ValueError("Judge returned no complete output.")
                return result.output_text
            except openai.APIError as error:
                if (isinstance(error, openai.APIConnectionError)
                        or isinstance(error, openai.RateLimitError) and error.code != "insufficient_quota"
                        or (getattr(error, "status_code", None) or 0) >= 500):
                    sleep(0.5)
                    raise TransientJudgeError() from None
                raise

        async def a_generate(self, prompt, schema=None):
            from anyio import to_thread

            return await to_thread.run_sync(self.generate, prompt, schema)

        def get_model_name(self):
            return name

    return Judge()

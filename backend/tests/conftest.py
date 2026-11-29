import os

import pytest


@pytest.fixture(autouse=True)
def isolate_external_settings(monkeypatch):
    for name in tuple(os.environ):
        if name.upper().startswith(("APP_", "LANGFUSE_", "OPENAI_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APP_LANGFUSE_ENABLED", "false")

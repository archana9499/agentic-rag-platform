# Langfuse Cloud validation on Windows

This smoke test emits two synthetic traces and synthetic delivery markers. It sends no PDF text, questions, tool arguments, or answers, and never calls OpenAI. The default command uses an in-memory span exporter.

## Configure privately

In Langfuse Cloud, open your project's **Settings → API Keys** and create project credentials. Find the base URL for the region containing the project. EU uses `https://cloud.langfuse.com`. US uses `https://us.cloud.langfuse.com`. [Project API keys and regional endpoints](https://langfuse.com/docs/api-and-data-platform/features/public-api)

From the repository root in PowerShell:

```powershell
if (-not (Test-Path backend/.env)) {
    Copy-Item backend/.env.example backend/.env
}
notepad.exe backend/.env
```

Set these entries in the ignored local file, retaining existing OpenAI settings. Paste credentials privately in the editor.

```dotenv
APP_LANGFUSE_ENABLED=true
LANGFUSE_PUBLIC_KEY=
LANGFUSE_SECRET_KEY=
LANGFUSE_BASE_URL=https://cloud.langfuse.com
```

Set the correct regional URL if your project is outside the EU. Existing environment variables override the dotenv file. Restart an already running backend to apply the settings.

```powershell
$env:PYTHONPATH = (Resolve-Path backend).Path
$Python = 'backend/.venv/Scripts/python.exe'
& $Python -c "from app.core.config import Settings; s=Settings(); print('Langfuse enabled:', s.langfuse_enabled); print('Project key pair present:', bool(s.langfuse_public_key and s.langfuse_secret_key))"
& $Python -m evaluation.trace_smoke
```

After explicit approval for external Langfuse delivery, run:

```powershell
& $Python -m evaluation.trace_smoke --deliver
```

Search the configured project for the two printed trace IDs. Confirm both `chat.request` roots have `synthetic=true`. In the Standard trace, look for embedding, retrieval, context assembly, and generation under the root. In the agent trace, verify `agent.execution → mcp.tool → qdrant.retrieval`. Each trace should show the synthetic delivery score. Inspect the metadata to confirm request IDs, operation names, timing, and the absence of content. An SDK flush or a printed trace ID alone cannot verify delivery. Keep these synthetic traces and scores out of benchmark comparisons.

## What application traces contain

The real request pipeline records model and prompt version, retrieval settings and candidate counts, operation and request latency, citation and evidence counts, MCP tool name and outcome, and available token counts. The runner links actual evaluation scores to their source request trace. Credentials and request content are not part of these application observations.

For future evaluations, judge usage is captured directly from each OpenAI Responses result. Each row includes total judge calls, how many returned usage, and the sum of reported input and output tokens when available. Cost is an estimate from the configured rates and reported usage only. Missing or failed responses can leave it partial or unavailable. Earlier evaluations cannot be backfilled from their score files. [OpenAI token counting](https://developers.openai.com/api/docs/guides/token-counting)

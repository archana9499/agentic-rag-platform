# One-question live integration smoke test

Run from the repository root in Windows PowerShell. Keep OpenAI and Langfuse credentials out of commands, logs, and output files. Obtain explicit approval for the one paid run before executing the final command.

```powershell
$ErrorActionPreference = 'Stop'
$Python = 'backend/.venv/Scripts/python.exe'
$env:PYTHONPATH = (Resolve-Path backend).Path
& $Python -m pip install --index-url https://download.pytorch.org/whl/cpu torch
& $Python -m pip install -r backend/requirements-retrieval.txt -r backend/requirements-evaluation.txt

if (-not (Test-Path backend/.env)) { Copy-Item backend/.env.example backend/.env }
notepad.exe backend/.env
```

In the ignored file, set `OPENAI_API_KEY` for a funded project with access to `gpt-5.4-mini-2026-03-17`. Optionally set `APP_LANGFUSE_ENABLED=true`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and `LANGFUSE_BASE_URL` for your Langfuse project. Leave `APP_LLM_TEMPERATURE` unset for this run. Shell environment variables take precedence over the file.

```powershell
& $Python -c "from app.core.config import Settings; s=Settings(); print('OpenAI configured:', bool(s.openai_api_key and s.openai_api_key.get_secret_value().strip())); print('Langfuse configured:', bool(s.langfuse_enabled and s.langfuse_public_key and s.langfuse_secret_key))"

$Work = Join-Path 'experiments/private' ('live-smoke-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Work | Out-Null
$env:APP_STORAGE_DIR = Join-Path $Work 'fixture-validation'
$Dataset = 'evaluation/fixtures/dataset.json'
$Manifest = Join-Path $Work 'corpus.json'
$Prices = Join-Path $Work 'prices.json'
$Sources = Join-Path $Work 'sources.json'
$Output = Join-Path $Work 'result'
$PdfRoot = 'evaluation/fixtures'
@(
  @{ id='garden'; filename='garden.pdf'; source='Repository synthetic fixture'; license='Project-created fixture'; privacy='public' }
  @{ id='archive'; filename='archive.pdf'; source='Repository synthetic fixture'; license='Project-created fixture'; privacy='public' }
) | ConvertTo-Json | Set-Content -Encoding ascii $Sources
@{ generation=@{input=0.75;output=4.50}; judge=@{input=0.75;output=4.50} } |
  ConvertTo-Json | Set-Content -Encoding ascii $Prices

& $Python -m evaluation.runner $Dataset --dry-run --seed-fixtures
if ($LASTEXITCODE -ne 0) { throw 'Fixture validation failed.' }
& $Python -m experiments.prepare import --input $Sources --pdf-root $PdfRoot --manifest $Manifest --version synthetic-live-smoke-v1
if ($LASTEXITCODE -ne 0) { throw 'Corpus import failed.' }
& $Python -m experiments.prepare prepare --pdf-root $PdfRoot --manifest $Manifest --chunk-size 300 --chunk-overlap 50
if ($LASTEXITCODE -ne 0) { throw 'Local fixture ingestion failed.' }

$env:APP_CHAT_CONTEXT_TOKENS = '4000'
$env:APP_LLM_MAX_OUTPUT_TOKENS = '512'
$env:APP_LLM_RETRIES = '0'
$env:APP_AGENT_MAX_TURNS = '4'
$env:APP_AGENT_MAX_TOOL_CALLS = '4'
$Model = 'gpt-5.4-mini-2026-03-17'
$Options = @($Dataset,'--question-id','fixture-beds','--corpus-manifest',$Manifest,
  '--chunk-size','300','--chunk-overlap','50','--top-k','3','--threshold','0',
  '--max-questions','1','--max-requests','2','--concurrency','1',
  '--model',$Model,'--judge','--judge-model',$Model,'--judge-mode','standard',
  '--judge-metric','faithfulness','--judge-metric','answer_relevancy',
  '--max-judge-calls','8','--judge-output-tokens','512','--judge-input-bytes','8000',
  '--agent-input-estimate','16000','--prices',$Prices,'--max-spend','0.15','--output',$Output)
& $Python -m evaluation.runner @Options --dry-run
if ($LASTEXITCODE -ne 0) { throw 'Smoke preflight failed.' }
```

The estimated reservation is **$0.128952 USD** at $0.75 per million uncached input tokens and $4.50 per million output tokens. The runner stops before generation if the estimate exceeds the **$0.15** cap. The agent input figure is an estimate. Provider billing may differ. Recheck rates if you change models or use a regional endpoint. [OpenAI model pricing](https://developers.openai.com/api/docs/models/gpt-5.4-mini)

Prepare the local vector index before the paid run. This may download MiniLM weights. It does not call OpenAI.

```powershell
$QdrantProject = 'knowledge-live-smoke-qdrant'
$env:QDRANT_PORT = '16334'
$env:APP_QDRANT_URL = 'http://localhost:16334'
docker compose -p $QdrantProject up -d qdrant
if ($LASTEXITCODE -ne 0) { throw 'Could not start isolated Qdrant.' }
Invoke-RestMethod http://localhost:16334/readyz
& $Python -m experiments.prepare prepare --pdf-root $PdfRoot --manifest $Manifest --chunk-size 300 --chunk-overlap 50 --index
if ($LASTEXITCODE -ne 0) { throw 'Index preparation failed.' }
# Stop here until the user explicitly approves the paid smoke run.
# & $Python -m evaluation.runner @Options --live
```

## Verify after an approved run

Open `$Output/results.json`. Expect exactly two rows for `fixture-beds`. In each answered row, look for twelve raised beds and verify every inline citation number resolves to a structured citation. At least one citation should cover the labeled span `[0, 40)` of physical page 1 of `garden.pdf`, with the document ID matching the corpus snapshot’s SHA-256 entry. Check retrieval, generation, and total latency. In the agent row, inspect tool arguments indirectly through the recorded evidence and confirm a successful search call and usable evidence. In the Standard row, check that both requested judge metrics completed. Report failures and abstentions as observed.

If Langfuse is enabled, open each exported trace ID in your project. Confirm each root is `chat.request` and its child observations belong to that trace. On the agent trace, check that `mcp.tool` is under `agent.execution` and that retrieval work from search is nested under the tool. Verify the Standard trace contains retrieval, context assembly, and generation observations and receives both judge scores. A missing cloud trace stays unverified even if the application returns a trace ID.

Compare `reserved_usd` and the usage-derived generation and judge estimates against provider usage for the approved run. Judge estimates cover responses with reported usage. Generation estimates may exclude failed calls. Record billing as unavailable if it cannot be isolated. [Synthetic Langfuse verification](observability-smoke.md)

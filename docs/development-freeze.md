# Development benchmark freeze

Use this workflow for the 16-item development split. The official approval gate in `experiments.prepare approve --official` still requires all 50 questions and their official category distribution.

From the repository root in PowerShell:

```powershell
$env:PYTHONPATH = (Resolve-Path backend).Path
& backend/.venv/Scripts/python.exe -m experiments.freeze_development --corpus-root experiments/private/phase-7b-5 --review-root experiments/private/phase-7c-dev --output-root experiments/private/phase-7c-dev/frozen
Get-FileHash -Algorithm SHA256 experiments/private/phase-7c-dev/frozen/phase-7c-development-v1/dataset.json
```

The command matches the reviewed question content and decision history, verifies the seven development PDFs against the corpus manifest, and ingests them into temporary SQLite. It checks the development quotas, approval metadata, evidence offsets, blocked pages, and the existing baseline chunk references. It also calls the unchanged official gate and expects the distribution rejection for this subset. The temporary store is discarded. No held-out PDF content, model calls, or retrieval index is needed.

The checksum is SHA-256 of the exact `dataset.json` bytes: compact UTF-8 JSON with lexicographically sorted object keys, preserved array order, and no trailing newline. Evidence remains in the reviewed array order, including the five separate dev-10 ranges. The local manifest records the schema and dataset versions, development document hashes, review and corpus identities, evidence restrictions, and both gate outcomes.

Rerunning with identical inputs verifies the existing snapshot bytes. A different or incomplete snapshot at the destination raises an error. A later approved change requires a new dataset version. The evidence checks verify source identity and offsets. Human review supplies the answer and abstention judgments. The freeze performs no agent grading and carries no mandatory MCP sequence.

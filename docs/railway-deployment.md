# Railway portfolio deployment

Use one Railway project, one public Aurora service, one private Qdrant service, and two persistent volumes. The root Dockerfile builds React and serves it from FastAPI on the same origin. SQLite, uploads, model cache and usage reservations live on the Aurora volume. Qdrant stores vectors on its own private volume.

```mermaid
flowchart LR
  Visitor -->|HTTPS| Aurora["Aurora · React + FastAPI"]
  Aurora -->|Private network| Qdrant
  Aurora --- Data[("Aurora volume · /data")]
  Qdrant --- Vectors[("Qdrant volume · /qdrant/storage")]
  Aurora -. "Live AI disabled by default" .-> OpenAI
```

[Railway Dockerfiles](https://docs.railway.com/builds/dockerfiles) · [Private networking](https://docs.railway.com/networking/private-networking) · [Volumes](https://docs.railway.com/volumes) · [Health checks](https://docs.railway.com/deployments/healthchecks)

## Owner setup

1. Review the Git index and history from a real checkout before publishing. Keep `.env` files, private runs, review packets, datasets, uploads and databases out. The root Docker context allows only the runtime code, declared dependencies and the public report assets. Verify the prior exposed key was revoked.
2. Create or reuse one Railway project. Add Aurora from the GitHub repo root. Select the root Dockerfile and one replica. Attach a volume at `/data`.
3. Add a service named `qdrant` from `qdrant/qdrant:v1.17.0`. Attach a volume at `/qdrant/storage`. Leave public networking disabled for Qdrant. If necessary, set `QDRANT__SERVICE__HOST=::` to listen on Railway's private IPv6 address. Confirm the actual private DNS name in the Railway project.
4. Generate a public domain for Aurora. Set its exact HTTPS origin without a trailing slash. Apply the values from `.env.production.example` in Aurora's Variables panel.

| Variable | Initial value |
| --- | --- |
| `APP_PUBLIC_DEMO` | `true` |
| `APP_DEMO_ORIGIN` | Exact HTTPS origin for the generated Aurora domain |
| `APP_QDRANT_URL` | `http://qdrant.railway.internal:6333` or the project's actual private DNS name |
| `APP_STORAGE_DIR` | `/data` |
| `APP_DEMO_LIVE_AI` | `false` |
| `OPENAI_API_KEY` | Leave unset for the first deployment |
| `APP_LLM_MODEL` | `gpt-6-luna`, required by the optional live gate |
| `APP_LANGFUSE_ENABLED` | `false` |
| `APP_DEMO_DAILY_BUDGET_USD` | `0.50`, proposed and inactive while live AI is paused |
| `APP_DEMO_SESSION_AI_LIMIT` | `20` workflow requests per workspace per UTC day |
| `APP_DEMO_IP_AI_LIMIT` | `16` workflow requests per peer per UTC day |
| `APP_DEMO_SESSION_LIMIT` | `50` persisted anonymous workspaces |
| `APP_DEMO_TTL_SECONDS` | `3600` seconds from creation |

Comparison counts as two workflows against both quotas. The peer quota and shared budget can block a request before the workspace reaches 20. If you want a single peer to be eligible to use all 20 in one UTC day, set `APP_DEMO_IP_AI_LIMIT=20` or retain an existing value of at least 20. Leave the network quota at 16 to preserve that tighter limit. Visitors may share a peer quota when Railway proxies their requests.

5. Set Aurora's health-check path to `/readyz`. Allow at least 300 seconds for the first startup. It needs private Qdrant connectivity and the pinned MiniLM embedding files. A cold volume can download the existing pinned revision from Hugging Face at startup. Once staged on the volume, set `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` if the full cache is present. No OpenAI key or inference is needed to initialise synthetic samples. Readiness stays unavailable until startup succeeds.
6. Confirm the public URL serves the workspace and `/readyz`, sample search works, the technical report opens, and a private browser window cannot see a disposable upload from another window. Confirm Qdrant has no public route.

## Capacity and costs

Start with capacity for roughly 1–2 GB RAM for Aurora's CPU embedding runtime and 0.3–0.6 GB for Qdrant. Use one replica of each and measure steady-state memory and CPU before setting service limits. Allow at least 2 GB for the Aurora volume and 1 GB for Qdrant. Limit parallel ingestion and generation when tuning resource usage. This layout uses one worker because cleanup and in-flight admission are coordinated in that process.

Railway Hobby is a USD 5 monthly minimum that includes USD 5 in usage. An illustrative always-on profile averaging 1.5–2.5 GB RAM, 0.15–0.4 vCPU combined and 3 GB storage is about **USD 18–34 per month** before egress and model API charges. Actual use depends on load, model memory and uptime. OpenAI is billed separately. [Railway pricing](https://docs.railway.com/pricing)

## Demo guardrails and live-AI decision

The environment isolates the demo database and vector collection from local application and benchmark stores. Visitors receive an HttpOnly, SameSite=Strict cookie and Secure is set for HTTPS. Mutations require the configured origin. Visitors share a synthetic read-only sample and own at most three PDFs, 5 MiB each, 20 pages and 200,000 extracted characters per file. Workspaces expire after one hour. Periodic cleanup skips active work and retries failed vector deletion before discarding the session record. Upload notices explain data handling and discourage sensitive content. Standard, Agentic and MCP evidence operations receive the same server-derived document scope.

Live AI is paused by default. It requires an approved quota, an available pinned model and a dedicated server-side provider key. The app uses one concurrent workflow, no retries, up to two Agentic model turns and three tools, 1,000 question characters, two context turns and up to 700 answer tokens. Provider timeouts are at most 20 seconds. The service uses the socket peer for the network allowance and ignores client-supplied forwarded IPs. Behind Railway this may group visitors by proxy, which is conservative.

Each workflow reserves its maximum estimated usage in persistent SQLite before dispatch. Comparison reserves all three possible model sends and both visitor credits in one SQLite transaction, then runs its two lanes sequentially. An uncertain send retains the reservation and pauses new admissions for the UTC day. The previous lane's valid answer stays visible if the next lane fails.

Before forwarding each finalized inference request, both SDK transports use OpenAI's exact Responses input-token counter against the same input, instructions, schemas, tools and local continuation history. The cap is 12,288 input tokens. Answer output is capped at 700 tokens and rewrites at 220. Reasoning effort is set to none. Reconciliation includes reported output tokens, including any reasoning tokens billed as output. Provider conversation state, retries, hosted tools, and alternate endpoints are disallowed. The counter transmits the same scoped content to the provider and is documented as free. [Exact token count](https://developers.openai.com/api/docs/guides/token-counting) · [Counting charges](https://help.openai.com/en/articles/4936856-understanding-and-counting-tokens)

Reserve all input at the documented 12-hour cache-write rate of USD 0.25 per million and output at USD 0.50 per million. Add a conservative 10% margin for regional processing. At the enforced limits that gives USD 0.0037642 per answer send and USD 0.0035002 per rewrite. Actual metered usage is priced by uncached, cached and cache-write tokens. Unknown cache-write duration uses the higher rate. Missing or inconsistent accounting remains unresolved. These controls use an estimate, and the provider invoice follows its billing. [Luna pricing](https://developers.openai.com/api/docs/models/gpt-6-luna) · [Cache and regional rates](https://developers.openai.com/api/docs/pricing)

The isolated synthetic smoke plan is one Standard answer, one Agentic follow-up with rewriting and one Comparison. At most six answer sends, one rewrite send and seven free counters. The isolated maximum is **USD 0.0260854**. Use the synthetic garden sample, a localhost-only demo with its own ledger, zero retries and live approval specific to this run. Keep the public flag disabled until both the live smoke and a separate release decision are complete.

To pause live AI, set `APP_DEMO_LIVE_AI=false` and redeploy only Aurora. A provider-side key revocation is the immediate emergency stop. Keep the initial public deployment in search-only mode until the owner approves a budget and verifies the model and live paths. PDF parsing remains in the application process. Public exposure outside a limited portfolio pilot calls for service monitoring, ingress abuse controls and a stronger parser isolation boundary.


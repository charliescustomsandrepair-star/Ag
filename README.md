# Kai 9000

Kai 9000 is an authenticated orchestration service for Git-triggered autonomous software work.
It provides persistent SQLite task history, intent routing, bounded retries, isolated
OpenHands SDK workers, validation, a bundled local LLM (Ollama), optional Groq synthesis,
and optional Coolify deployment.

## Quick start

```sh
cp .env.example .env
./scripts/bootstrap.sh
```

No LLM API key is required: the Compose stack includes an Ollama service and Kai talks to
it over its OpenAI-compatible endpoint. Bootstrap generates a private `KAI9000_API_TOKEN`
in `.env`, builds and starts the services, pulls the local model into the Ollama volume,
and runs local checks. Run `./scripts/verify.sh` to review local and optional integration
configuration.

## Local LLM (default, no API key)

- The `ollama` service (official `ollama/ollama` image) serves the model on the internal
  Compose network at `http://ollama:11434/v1`; port 11434 is not published to the host.
- Default model: `qwen2.5-coder:7b` (`OLLAMA_MODEL`), exposed to OpenHands as
  `LLM_MODEL=openai/qwen2.5-coder:7b`. Qwen2.5-Coder 7B is a code-specialized model with
  tool-calling support and a 128k context window that runs on modest hardware; point
  `OLLAMA_MODEL`/`LLM_MODEL` at a larger tag (for example `qwen2.5-coder:14b`) on bigger
  machines. `./scripts/pull_model.sh` downloads the model into the `ollama-models` volume
  and is idempotent — bootstrap runs it automatically.
- Worker containers join the `kai9000-net` network (`KAI9000_WORKER_NETWORK`) so they can
  resolve the `ollama` hostname.
- Hosted providers stay optional: set `LLM_API_KEY` (or `GROQ_API_KEY`) plus a matching
  `LLM_MODEL` such as `groq/llama-3.3-70b-versatile`, and clear `LLM_BASE_URL`, to run
  tasks against a hosted model instead. `GROQ_API_KEY` alone also enables the optional
  Groq intent-synthesis step.

The API is available at `http://localhost:9000`.

## API

```sh
# Health
curl http://localhost:9000/health

# Load the local token without printing it.
set -a
. ./.env
set +a

# Submit work
curl -X POST http://localhost:9000/tasks \
  -H "Authorization: Bearer $KAI9000_API_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"intent":"Research the repository, validate it, and fix failures","repository":"https://github.com/owner/repository.git"}'

# Inspect work
curl -H "Authorization: Bearer $KAI9000_API_TOKEN" http://localhost:9000/tasks
curl -H "Authorization: Bearer $KAI9000_API_TOKEN" http://localhost:9000/tasks/TASK_ID
```

Task and deployment endpoints require `Authorization: Bearer <KAI9000_API_TOKEN>`. The health
endpoint is public and reports whether required integrations are ready. GitHub webhook requests
must include a valid HMAC signature and require `GITHUB_WEBHOOK_SECRET`.

The GitHub Actions workflow dispatches a task, polls it to completion, and asks Kai to open a
pull request for validated changes. Set `KAI9000_WEBHOOK_URL` to the public HTTPS `/tasks`
endpoint and configure both `KAI9000_WEBHOOK_URL` and `KAI9000_API_TOKEN` as repository secrets
with `./scripts/configure_github.sh`. The workflow passes its short-lived GitHub token to Kai
only for repository clone/push and PR creation; that token is kept in memory and is never sent
to the OpenHands worker or saved in SQLite.

## Coolify deployment

Create a Docker Compose application in Coolify and set its compose file to `coolify.yml`.
Configure `KAI9000_API_TOKEN` in Coolify — no LLM key is needed, the bundled Ollama service
runs the model locally (pull it once with `./scripts/pull_model.sh` or
`docker compose exec ollama ollama pull qwen2.5-coder:7b`). Set the optional Coolify
deployment variables if tasks should trigger deployments. Expose port `9000` behind HTTPS
and preserve the declared data/workspace/model volumes. If Coolify renames the Compose
network, set `KAI9000_WORKER_NETWORK` to the actual network name so worker containers can
reach the `ollama` service.

## Security

- Each OpenHands SDK worker runs in a separate container with 2 GB memory, CPU/process limits,
  dropped Linux capabilities, and no Docker socket. Repository validation also runs inside
  that restricted worker before a task succeeds. Workers join the Compose network to reach
  the local Ollama service; with a hosted provider they need outbound network access instead.
- Kai itself mounts `/var/run/docker.sock` to launch worker containers. Docker socket access
  grants control of the Docker host; only run Kai on a trusted host and expose port 9000 behind
  HTTPS and network access controls.
- Task API access is protected by a generated bearer token; GitHub webhooks fail closed unless
  signature verification is configured.
- Never commit `.env` or API credentials.
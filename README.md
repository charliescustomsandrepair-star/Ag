# Kai 9000

Kai 9000 is an authenticated orchestration service for Git-triggered autonomous software work.
It provides persistent SQLite task history, intent routing, bounded retries, isolated
OpenHands SDK workers, validation, optional Groq synthesis, and optional Coolify deployment.

## Quick start

```sh
cp .env.example .env
# Add GROQ_API_KEY (or LLM_API_KEY) before submitting tasks.
./scripts/bootstrap.sh
```

Bootstrap generates a private `KAI9000_API_TOKEN` in `.env`, builds and starts the service,
and runs local checks. Add an LLM provider key before submitting tasks. Run
`./scripts/verify.sh` to review local and optional integration configuration.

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
Configure `KAI9000_API_TOKEN` and one LLM key (`LLM_API_KEY` or `GROQ_API_KEY`) in Coolify.
Set the optional Coolify deployment variables if tasks should trigger deployments. Expose
port `9000` behind HTTPS and preserve the declared data/workspace volumes.

## Security

- Each OpenHands SDK worker runs in a separate container with 2 GB memory, CPU/process limits,
  dropped Linux capabilities, and no Docker socket. Repository validation also runs inside
  that restricted worker before a task succeeds. Workers need outbound network access to
  reach the configured LLM provider.
- Kai itself mounts `/var/run/docker.sock` to launch worker containers. Docker socket access
  grants control of the Docker host; only run Kai on a trusted host and expose port 9000 behind
  HTTPS and network access controls.
- Task API access is protected by a generated bearer token; GitHub webhooks fail closed unless
  signature verification is configured.
- Never commit `.env` or API credentials.
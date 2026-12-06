import json
import os
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .orchestrator import Kai9000
from .storage import Store


MAX_REQUEST_BYTES = 1_048_576


class RequestTooLargeError(ValueError):
    pass


def load_env_file(path: str = ".env") -> None:
    if not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8") as environment_file:
        for line in environment_file:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


load_env_file()


def llm_configured() -> bool:
    """True when tasks can run: a hosted key OR a local LLM endpoint."""
    return bool(
        os.getenv("LLM_API_KEY")
        or os.getenv("GROQ_API_KEY")
        or os.getenv("LLM_BASE_URL")
    )


DB_PATH = os.getenv("KAI9000_DB", "data/kai9000.db")
store = Store(DB_PATH)
kai = Kai9000(store)


def read_json(handler: BaseHTTPRequestHandler) -> dict:
    body = read_raw_body(handler)
    payload = json.loads(body.decode()) if body else {}
    if not isinstance(payload, dict):
        raise ValueError("JSON request body must be an object")
    return payload


def read_raw_body(handler: BaseHTTPRequestHandler) -> bytes:
    try:
        length = int(handler.headers.get("Content-Length", "0"))
    except ValueError as error:
        raise ValueError("invalid Content-Length header") from error
    if length < 0:
        raise ValueError("Content-Length cannot be negative")
    if length > MAX_REQUEST_BYTES:
        raise RequestTooLargeError("request body exceeds 1 MiB")
    if not length:
        return b""
    return handler.rfile.read(length)


class Handler(BaseHTTPRequestHandler):
    server_version = "Kai9000/1.0"

    def send_json(self, status: int, payload: object) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def authorize_api_request(self) -> bool:
        token = os.getenv("KAI9000_API_TOKEN")
        if not token:
            self.send_json(503, {"error": "API authentication is not configured"})
            return False
        expected = f"Bearer {token}"
        supplied = self.headers.get("Authorization", "")
        if not hmac.compare_digest(supplied, expected):
            self.send_json(401, {"error": "valid bearer token required"})
            return False
        return True

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/health":
            diagnostics = kai.diagnostics()
            required_ready = all(
                diagnostics[name]
                for name in ("docker_daemon", "llm", "api_auth", "openhands_sdk")
            )
            status = "ok" if required_ready else "degraded"
            self.send_json(200, {"status": status, "service": "kai9000", "integrations": diagnostics})
        elif path == "/tasks":
            if not self.authorize_api_request():
                return
            try:
                limit = int(parse_qs(urlparse(self.path).query).get("limit", ["100"])[0])
                if not 1 <= limit <= 1000:
                    raise ValueError("limit must be between 1 and 1000")
                self.send_json(200, {"tasks": store.list_tasks(limit)})
            except ValueError as error:
                self.send_json(400, {"error": str(error)})
        elif path.startswith("/tasks/"):
            if not self.authorize_api_request():
                return
            task_id = path.removeprefix("/tasks/")
            task = store.get_task(task_id)
            self.send_json(200 if task else 404, task or {"error": "task not found"})
        else:
            self.send_json(404, {"error": "not found"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path in ("/tasks", "/deploy/coolify") and not self.authorize_api_request():
            return
        try:
            if path == "/tasks":
                payload = read_json(self)
                intent = payload.get("intent")
                repository = payload.get("repository")
                if not isinstance(intent, str):
                    self.send_json(400, {"error": "intent must be a string"})
                    return
                if repository is not None and not isinstance(repository, str):
                    self.send_json(400, {"error": "repository must be a string or null"})
                    return
                github_token = payload.get("github_token")
                if github_token is not None and not isinstance(github_token, str):
                    self.send_json(400, {"error": "github_token must be a string or null"})
                    return
                if not llm_configured():
                    self.send_json(503, {"error": "configure LLM_BASE_URL for a local LLM or set LLM_API_KEY/GROQ_API_KEY"})
                    return
                task = kai.submit(intent, repository, github_token)
                self.send_json(202, task)
            elif path == "/webhooks/github":
                body = read_raw_body(self)
                secret = os.getenv("GITHUB_WEBHOOK_SECRET")
                if not secret:
                    self.send_json(503, {"error": "GitHub webhook signature verification is not configured"})
                    return
                signature = self.headers.get("X-Hub-Signature-256", "")
                expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
                if not hmac.compare_digest(signature, expected):
                    self.send_json(401, {"error": "invalid GitHub webhook signature"})
                    return
                if not llm_configured():
                    self.send_json(503, {"error": "configure LLM_BASE_URL for a local LLM or set LLM_API_KEY/GROQ_API_KEY"})
                    return
                payload = json.loads(body.decode()) if body else {}
                if not isinstance(payload, dict):
                    self.send_json(400, {"error": "GitHub payload must be a JSON object"})
                    return
                head_commit = payload.get("head_commit")
                intent = (
                    head_commit.get("message")
                    if isinstance(head_commit, dict)
                    else None
                )
                repository_data = payload.get("repository")
                if not isinstance(intent, str) or not intent.strip():
                    full_name = (
                        repository_data.get("full_name", "")
                        if isinstance(repository_data, dict)
                        else ""
                    )
                    intent = f"Validate push to repository {full_name}"
                repository = (
                    repository_data.get("clone_url")
                    if isinstance(repository_data, dict)
                    else None
                )
                if not isinstance(repository, str):
                    self.send_json(400, {"error": "GitHub payload is missing repository.clone_url"})
                    return
                task = kai.submit(intent, repository)
                self.send_json(202, task)
            elif path == "/deploy/coolify":
                payload = read_json(self)
                task_id = payload.get("task_id")
                if not isinstance(task_id, str) or not task_id:
                    self.send_json(400, {"error": "task_id must be a non-empty string"})
                    return
                task = store.get_task(task_id)
                if not task:
                    self.send_json(404, {"error": "task not found"})
                    return
                from dataclasses import dataclass
                @dataclass
                class DeployTask:
                    id: str
                result = kai.deploy(DeployTask(task["id"]))
                self.send_json(200, result)
            else:
                self.send_json(404, {"error": "not found"})
        except RequestTooLargeError as error:
            self.send_json(413, {"error": str(error)})
        except (ValueError, json.JSONDecodeError) as error:
            self.send_json(400, {"error": str(error)})
        except Exception as error:
            self.send_json(500, {"error": str(error)})

    def log_message(self, format: str, *args: object) -> None:
        print(f"{self.address_string()} - {format % args}", flush=True)


def main() -> None:
    host = os.getenv("KAI9000_HOST", "0.0.0.0")
    port = int(os.getenv("KAI9000_PORT", "9000"))
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Kai 9000 listening on http://{host}:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

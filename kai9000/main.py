import json
import os
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .orchestrator import Kai9000
from .storage import Store


MAX_REQUEST_BYTES = 1_048_576

CHAT_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kai 9000</title>
<style>
  body { font-family: system-ui, sans-serif; margin: 0; background: #111; color: #eee; }
  header { padding: 12px 16px; background: #1c1c1c; font-size: 20px; font-weight: 700; }
  #log { padding: 12px 16px 120px; }
  .msg { margin: 10px 0; padding: 10px 12px; border-radius: 10px; white-space: pre-wrap; word-break: break-word; }
  .you { background: #1f3a5f; }
  .kai { background: #222; }
  .status { color: #999; font-size: 14px; }
  footer { position: fixed; bottom: 0; left: 0; right: 0; background: #1c1c1c; padding: 10px; }
  #token { width: 100%; box-sizing: border-box; margin-bottom: 8px; padding: 8px; font-size: 14px; }
  #row { display: flex; gap: 8px; }
  #text { flex: 1; padding: 12px; font-size: 17px; }
  #send { padding: 12px 20px; font-size: 17px; font-weight: 700; }
</style>
</head>
<body>
<header>Kai 9000</header>
<div id="log"></div>
<footer>
  <input id="token" type="password" placeholder="API token (saved on this device)">
  <div id="row">
    <input id="text" type="text" placeholder="Tell Kai 9000 what to do...">
    <button id="send">Send</button>
  </div>
</footer>
<script>
const log = document.getElementById('log');
const tokenBox = document.getElementById('token');
const textBox = document.getElementById('text');
tokenBox.value = localStorage.getItem('kai9000_token') || '';
tokenBox.addEventListener('change', () => localStorage.setItem('kai9000_token', tokenBox.value.trim()));

function add(cls, text) {
  const d = document.createElement('div');
  d.className = 'msg ' + cls;
  d.textContent = text;
  log.appendChild(d);
  window.scrollTo(0, document.body.scrollHeight);
  return d;
}

async function poll(id, statusEl) {
  for (;;) {
    const r = await fetch('/tasks/' + id, { headers: { 'Authorization': 'Bearer ' + tokenBox.value.trim() } });
    const t = await r.json();
    if (!r.ok) { statusEl.textContent = 'Error: ' + (t.error || r.status); return; }
    statusEl.textContent = 'Kai 9000: ' + t.status + '...';
    if (t.status === 'succeeded' || t.status === 'failed') {
      statusEl.remove();
      add('kai', typeof t.result === 'string' ? t.result : JSON.stringify(t.result, null, 2));
      return;
    }
    await new Promise(res => setTimeout(res, 3000));
  }
}

async function send() {
  const intent = textBox.value.trim();
  if (!intent) return;
  if (!tokenBox.value.trim()) { add('kai', 'Paste your API token in the box above first.'); return; }
  add('you', intent);
  textBox.value = '';
  const statusEl = add('kai status', 'Kai 9000: sending...');
  try {
    const r = await fetch('/tasks', {
      method: 'POST',
      headers: { 'Authorization': 'Bearer ' + tokenBox.value.trim(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ intent })
    });
    const t = await r.json();
    if (!r.ok) { statusEl.textContent = 'Error: ' + (t.error || r.status); return; }
    poll(t.id, statusEl);
  } catch (e) {
    statusEl.textContent = 'Error: ' + e.message;
  }
}

document.getElementById('send').addEventListener('click', send);
textBox.addEventListener('keydown', e => { if (e.key === 'Enter') send(); });
</script>
</body>
</html>
"""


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
    """True: the bundled local LLM (Ollama) needs no API key and is always
    configured."""
    return True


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

    def send_html(self, status: int, html: str) -> None:
        body = html.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path in ("/", "/chat"):
            self.send_html(200, CHAT_PAGE)
        elif path == "/health":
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
                    self.send_json(503, {"error": "the bundled local LLM is not available"})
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
                    self.send_json(503, {"error": "the bundled local LLM is not available"})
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

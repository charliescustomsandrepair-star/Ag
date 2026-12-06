import json
import importlib.util
import os
import shutil
import re
import base64
import subprocess
import threading
import time
import uuid
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlencode, urlparse

from .storage import Store


@dataclass
class Task:
    id: str
    intent: str
    repository: str | None
    github_token: str | None = None


class ConfigurationError(RuntimeError):
    pass


class Kai9000:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.max_retries = int(os.getenv("MAX_RETRIES", "3"))
        self.timeout = int(os.getenv("TASK_TIMEOUT_SECONDS", "1800"))
        if self.max_retries < 1:
            raise ValueError("MAX_RETRIES must be at least 1")
        if self.timeout < 1:
            raise ValueError("TASK_TIMEOUT_SECONDS must be at least 1")

    def route_intent(self, intent: str) -> str:
        lower = intent.lower()
        if any(word in lower for word in ("deploy", "release", "publish")):
            return "deploy"
        if any(word in lower for word in ("test", "check", "validate", "debug")):
            return "validate"
        if any(word in lower for word in ("fix", "repair", "resolve")):
            return "repair"
        if any(word in lower for word in ("build", "create", "implement", "scaffold")):
            return "implement"
        return "research"

    def submit(
        self,
        intent: str,
        repository: str | None = None,
        github_token: str | None = None,
    ) -> dict:
        task = Task(str(uuid.uuid4()), intent.strip(), repository, github_token)
        if not task.intent:
            raise ValueError("intent is required")
        if github_token and not repository:
            raise ValueError("a repository is required when a GitHub token is provided")
        if task.repository:
            repository_url = urlparse(task.repository)
            if (
                repository_url.scheme != "https"
                or not repository_url.netloc
                or repository_url.username
                or repository_url.password
            ):
                raise ValueError("repository must be a credential-free HTTPS URL")
            if github_token and repository_url.hostname != "github.com":
                raise ValueError("GitHub task tokens may only be used with github.com repositories")
        route = self.route_intent(task.intent)
        self.store.add_task(task.id, task.intent, task.repository)
        self.store.remember(f"intent:{task.id}", {"route": route, "intent": task.intent})
        self.store.add_event(task.id, "info", f"Routed intent to {route}")
        thread = threading.Thread(target=self.execute, args=(task,), daemon=True, name=f"kai-{task.id}")
        thread.start()
        return self.store.get_task(task.id)

    def groq_enrich(self, intent: str) -> str:
        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            return intent
        payload = json.dumps({
            "model": os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
            "messages": [
                {"role": "system", "content": "Convert this developer request into one concise, actionable engineering task."},
                {"role": "user", "content": intent},
            ],
            "temperature": 0,
        }).encode()
        request = urllib.request.Request(
            os.getenv("GROQ_API_URL", "https://api.groq.com/openai/v1/chat/completions"),
            data=payload,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                result = json.loads(response.read().decode())
            return result["choices"][0]["message"]["content"].strip()
        except Exception as error:
            self.store.add_event(None, "warning", f"Groq unavailable; using local routing: {error}")
            return intent

    def clone_repository(
        self, task: Task, timeout_seconds: float = 120
    ) -> str:
        if task.repository:
            repository_url = urlparse(task.repository)
            if (
                repository_url.scheme != "https"
                or not repository_url.netloc
                or repository_url.username
                or repository_url.password
            ):
                raise ValueError("repository must be a credential-free HTTPS URL")
            if task.github_token and repository_url.hostname != "github.com":
                raise ValueError("GitHub task tokens may only be used with github.com repositories")

        workspace = (
            "/workspace"
            if os.path.isdir("/workspace") and os.access("/workspace", os.W_OK)
            else os.path.abspath("workspace")
        )
        os.makedirs(workspace, exist_ok=True)
        task_workspace = os.path.join(workspace, task.id)
        checkout = os.path.join(task_workspace, "repo")
        agent_workspace = os.path.join(task_workspace, "agent")
        if os.path.lexists(task_workspace):
            shutil.rmtree(task_workspace)
        os.makedirs(task_workspace, exist_ok=True)
        if task.repository:
            if timeout_seconds <= 0:
                raise TimeoutError("task timed out before repository clone")
            git_environment = self._git_environment(task.github_token)
            subprocess.run(
                ["git", "clone", "--depth", "1", task.repository, checkout],
                check=True,
                timeout=min(120, timeout_seconds),
                capture_output=True,
                text=True,
                env=git_environment,
            )
            shutil.copytree(
                checkout,
                agent_workspace,
                ignore=shutil.ignore_patterns(".git"),
            )
        else:
            os.makedirs(agent_workspace, exist_ok=True)
        return agent_workspace

    @staticmethod
    def _git_environment(token: str | None = None) -> dict[str, str]:
        environment = {
            "PATH": os.getenv("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": os.getenv("HOME", "/home/kai"),
            "GIT_TERMINAL_PROMPT": "0",
        }
        if token:
            encoded = base64.b64encode(f"x-access-token:{token}".encode()).decode()
            environment.update(
                {
                    "GIT_CONFIG_COUNT": "1",
                    "GIT_CONFIG_KEY_0": "http.extraheader",
                    "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {encoded}",
                }
            )
        return environment

    def publish_changes(self, checkout: str, task: Task) -> dict:
        if not task.github_token or not task.repository:
            raise ConfigurationError("GitHub token and repository are required to publish changes")

        repository_url = urlparse(task.repository)
        if repository_url.hostname != "github.com":
            raise ConfigurationError("automatic pull requests require a github.com repository")
        repository_parts = repository_url.path.strip("/").removesuffix(".git").split("/")
        if len(repository_parts) != 2 or not all(
            re.fullmatch(r"[A-Za-z0-9_.-]+", part) for part in repository_parts
        ):
            raise ValueError("repository URL must identify a GitHub owner and repository")
        owner, repository = repository_parts

        repository_checkout = os.path.join(os.path.dirname(checkout), "repo")
        if not os.path.isdir(os.path.join(repository_checkout, ".git")):
            raise RuntimeError("trusted repository metadata is missing")

        for entry in os.scandir(repository_checkout):
            if entry.name == ".git":
                continue
            path = entry.path
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(path)
            else:
                os.unlink(path)
        shutil.copytree(
            checkout,
            repository_checkout,
            symlinks=True,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(".git"),
        )

        status = subprocess.run(
            ["git", "-C", repository_checkout, "status", "--porcelain"],
            check=True,
            capture_output=True,
            text=True,
        )
        if not status.stdout.strip():
            return {"created": False, "reason": "agent made no repository changes"}

        subprocess.run(
            ["git", "-C", repository_checkout, "add", "--all"],
            check=True,
            timeout=30,
        )
        staged = subprocess.run(
            ["git", "-C", repository_checkout, "diff", "--cached", "--quiet"],
            check=False,
            timeout=30,
        )
        if staged.returncode == 0:
            return {"created": False, "reason": "agent made no commit-ready changes"}
        if staged.returncode != 1:
            raise RuntimeError("could not inspect staged repository changes")

        branch = f"kai9000/{task.id}"
        commit_message = " ".join(task.intent.split())[:72] or "Automated repository update"
        subprocess.run(
            [
                "git", "-C", repository_checkout,
                "-c", "user.name=Kai 9000",
                "-c", "user.email=kai9000@users.noreply.github.com",
                "commit", "-m", commit_message,
            ],
            check=True,
            timeout=60,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            [
                "git", "-C", repository_checkout,
                "-c", "core.hooksPath=/dev/null",
                "push", "--no-verify", "origin", f"HEAD:refs/heads/{branch}",
            ],
            check=True,
            timeout=120,
            capture_output=True,
            text=True,
            env=self._git_environment(task.github_token),
        )

        api_request = urllib.request.Request(
            f"https://api.github.com/repos/{owner}/{repository}/pulls",
            data=json.dumps(
                {
                    "title": f"Kai 9000: {commit_message}"[:250],
                    "head": branch,
                    "base": os.getenv("GIT_DEFAULT_BRANCH", "main"),
                    "body": f"Automated change from Kai 9000 task `{task.id}`.",
                }
            ).encode(),
            headers={
                "Authorization": f"Bearer {task.github_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(api_request, timeout=30) as response:
            pull_request = json.loads(response.read().decode())
        return {
            "created": True,
            "number": pull_request["number"],
            "url": pull_request["html_url"],
            "branch": branch,
        }

    def run_openhands(
        self, checkout: str, task: Task, timeout_seconds: float
    ) -> tuple[subprocess.CompletedProcess[str], str]:
        api_key = os.getenv("LLM_API_KEY") or os.getenv("GROQ_API_KEY")
        base_url = os.getenv("LLM_BASE_URL") or None
        if not api_key and not base_url:
            raise ConfigurationError(
                "Configure LLM_BASE_URL for a local LLM (for example the "
                "bundled Ollama service) or set LLM_API_KEY/GROQ_API_KEY "
                "to run OpenHands tasks"
            )
        if not api_key:
            # Local OpenAI-compatible endpoints (Ollama) ignore the key,
            # but the worker's LLM client requires a non-empty value.
            api_key = "ollama"

        image = os.getenv("KAI9000_IMAGE", "kai9000:local")
        prompt = (
            self.groq_enrich(task.intent)
            + "\n\nBefore finishing, run the repository's appropriate tests and validation "
            "commands, fix any failures caused by your changes, and summarize the results."
        )
        workspace_volume = os.getenv("KAI9000_WORKSPACE_VOLUME")
        if workspace_volume:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", workspace_volume):
                raise ConfigurationError("KAI9000_WORKSPACE_VOLUME is invalid")
            mount = (
                f"type=volume,source={workspace_volume},target=/workspace,"
                f"volume-subpath={task.id}/agent"
            )
            working_dir = "/workspace"
        else:
            mount = f"type=bind,source={os.path.abspath(checkout)},target=/workspace"
            working_dir = "/workspace"

        default_model = (
            "openai/qwen2.5-coder:7b"
            if base_url
            else "groq/llama-3.3-70b-versatile"
        )
        worker_environment = {
            "PATH": os.getenv("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": os.getenv("HOME", "/home/kai"),
            "LLM_API_KEY": api_key,
            "LLM_MODEL": os.getenv("LLM_MODEL", default_model),
            "PYTHONPATH": "/app",
        }
        if base_url:
            worker_environment["LLM_BASE_URL"] = base_url
        # Workers must share the Compose network to resolve the local LLM
        # service hostname (for example "ollama"); fall back to the default
        # bridge network for hosted providers.
        worker_network = os.getenv("KAI9000_WORKER_NETWORK") or "bridge"
        for name in ("DOCKER_HOST", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH", "DOCKER_CONFIG"):
            if os.getenv(name):
                worker_environment[name] = os.environ[name]
        command = [
            "docker", "run", "--rm",
            "--interactive",
            "--network", worker_network,
            "--memory", "2g",
            "--cpus", "2",
            "--pids-limit", "256",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--mount", mount,
            "--workdir", working_dir,
            "--env", "LLM_API_KEY",
            "--env", "LLM_MODEL",
            "--env", "LLM_BASE_URL",
            "--env", "PYTHONPATH",
            image,
            "python",
            "/app/kai9000/worker.py",
        ]
        try:
            result = subprocess.run(
                command,
                input=json.dumps({"intent": prompt}),
                check=True,
                timeout=timeout_seconds,
                capture_output=True,
                text=True,
                env=worker_environment,
            )
        except subprocess.CalledProcessError as error:
            detail = (error.stderr or error.stdout or str(error)).strip()
            raise RuntimeError(f"OpenHands worker failed: {detail}") from error
        marker = next(
            (
                line.removeprefix("KAI9000_RESULT=")
                for line in reversed(result.stdout.splitlines())
                if line.startswith("KAI9000_RESULT=")
            ),
            None,
        )
        if marker is None:
            raise RuntimeError("OpenHands worker completed without a validation result")
        try:
            worker_result = json.loads(marker)
        except json.JSONDecodeError as error:
            raise RuntimeError("OpenHands worker returned invalid result data") from error
        if not isinstance(worker_result, dict):
            raise RuntimeError("OpenHands worker returned invalid result data")
        validation = worker_result.get("validation")
        if (
            worker_result.get("execution_status") != "finished"
            or not isinstance(validation, str)
        ):
            raise RuntimeError("OpenHands worker did not report successful validation")
        return result, validation

    def deploy(self, task: Task) -> dict:
        webhook = os.getenv("COOLIFY_WEBHOOK_URL")
        if webhook:
            request = urllib.request.Request(
                webhook,
                data=json.dumps({"source": "kai9000", "task_id": task.id}).encode(),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {os.getenv('COOLIFY_API_TOKEN', '')}",
                },
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                return {"deployed": True, "status": response.status}

        api_url = os.getenv("COOLIFY_API_URL")
        application_uuid = os.getenv("COOLIFY_APPLICATION_UUID")
        api_token = os.getenv("COOLIFY_API_TOKEN")
        if not api_url or not application_uuid or not api_token:
            return {
                "deployed": False,
                "reason": "Configure COOLIFY_WEBHOOK_URL or COOLIFY_API_URL, COOLIFY_APPLICATION_UUID, and COOLIFY_API_TOKEN",
            }
        url = f"{api_url.rstrip('/')}/api/v1/deploy?{urlencode({'uuid': application_uuid})}"
        request = urllib.request.Request(
            url,
            data=b"",
            headers={
                "Authorization": f"Bearer {api_token}",
                "Accept": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            return {"deployed": True, "status": response.status}

    def diagnostics(self) -> dict:
        docker_available = shutil.which("docker") is not None
        docker_daemon = False
        if docker_available:
            try:
                result = subprocess.run(
                    ["docker", "info", "--format", "{{.ServerVersion}}"],
                    timeout=10,
                    capture_output=True,
                    text=True,
                )
                docker_daemon = result.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                docker_daemon = False
        def _module_available(name: str) -> bool:
            try:
                return importlib.util.find_spec(name) is not None
            except (ImportError, ValueError):
                return False

        return {
            "llm": bool(
                os.getenv("LLM_API_KEY")
                or os.getenv("GROQ_API_KEY")
                or os.getenv("LLM_BASE_URL")
            ),
            "llm_local": bool(os.getenv("LLM_BASE_URL")),
            "groq_synthesis": bool(os.getenv("GROQ_API_KEY")),
            "openhands_sdk": (
                _module_available("openhands") and _module_available("openhands.sdk")
            ),
            "api_auth": bool(os.getenv("KAI9000_API_TOKEN")),
            "github_webhook_signature": bool(os.getenv("GITHUB_WEBHOOK_SECRET")),
            "docker_cli": docker_available,
            "docker_daemon": docker_daemon,
            "coolify": bool(os.getenv("COOLIFY_WEBHOOK_URL") or (
                os.getenv("COOLIFY_API_URL")
                and os.getenv("COOLIFY_APPLICATION_UUID")
                and os.getenv("COOLIFY_API_TOKEN")
            )),
        }

    def execute(self, task: Task) -> None:
        route = self.store.recall(f"intent:{task.id}", {}).get("route", "research")
        self.store.update_task(task.id, "running")
        last_error = ""
        deadline = time.monotonic() + self.timeout
        attempts = 0
        output = None
        for attempt in range(1, self.max_retries + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                last_error = f"TimeoutError: task exceeded {self.timeout} seconds"
                break
            attempts = attempt
            self.store.update_task(task.id, "running", attempts=attempt)
            try:
                checkout = self.clone_repository(task, remaining)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"task exceeded {self.timeout} seconds during repository setup"
                    )
                result, validation = self.run_openhands(checkout, task, remaining)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"task exceeded {self.timeout} seconds during agent execution"
                    )
                output = {
                    "route": route,
                    "attempt": attempt,
                    "stdout": result.stdout[-20000:],
                    "validation": validation,
                    "workspace": checkout,
                }
                break
            except ConfigurationError as error:
                last_error = f"{type(error).__name__}: {error}"
                self.store.add_event(task.id, "error", last_error)
                break
            except Exception as error:
                last_error = f"{type(error).__name__}: {error}"
                self.store.add_event(task.id, "warning", f"Attempt {attempt} failed: {last_error}")
                remaining = deadline - time.monotonic()
                if attempt < self.max_retries and remaining > 0:
                    time.sleep(min(2 ** (attempt - 1), 30, remaining))
        if output is None:
            self.store.update_task(task.id, "failed", {"error": last_error}, attempts)
            return

        try:
            if task.github_token:
                output["pull_request"] = self.publish_changes(checkout, task)
            if route == "deploy":
                output["deployment"] = self.deploy(task)
        except Exception as error:
            last_error = f"{type(error).__name__}: {error}"
            self.store.add_event(task.id, "error", f"Post-validation step failed: {last_error}")
            self.store.update_task(
                task.id,
                "failed",
                {"error": last_error, "partial_result": output},
                attempts,
            )
            return

        self.store.update_task(task.id, "succeeded", output, attempts)
        self.store.add_event(task.id, "info", "Task completed and validated")

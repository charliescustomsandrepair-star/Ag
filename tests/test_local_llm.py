"""Bundled local LLM: tasks must run with NO API key at all."""
import contextlib
import importlib.machinery
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def make_module(name):
    module = types.ModuleType(name)
    module.__spec__ = importlib.machinery.ModuleSpec(name, loader=None)
    module.__path__ = []
    return module


def install_fake_sdk_modules():
    """Stand-ins for pydantic + OpenHands SDK so worker.py imports anywhere."""
    pydantic = make_module("pydantic")
    pydantic.SecretStr = lambda value: value

    sdk = make_module("openhands.sdk")

    class FakeState:
        id = "conversation-1"

        class execution_status:
            value = "finished"

    class FakeConversation:
        def __init__(self, agent=None, workspace=None):
            self.agent = agent
            self.workspace = workspace
            self.state = FakeState()

        def send_message(self, message):
            pass

        def run(self):
            return None

    class FakeLLM:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    sdk.Conversation = FakeConversation
    sdk.LLM = FakeLLM

    preset = make_module("openhands.tools.preset.default")
    preset.get_default_agent = lambda llm=None, cli_mode=False: ("agent", llm, cli_mode)

    sys.modules.update(
        {
            "pydantic": pydantic,
            "openhands": make_module("openhands"),
            "openhands.sdk": sdk,
            "openhands.tools": make_module("openhands.tools"),
            "openhands.tools.preset": make_module("openhands.tools.preset"),
            "openhands.tools.preset.default": preset,
        }
    )


install_fake_sdk_modules()

from kai9000 import worker  # noqa: E402
from kai9000.orchestrator import Kai9000, Task  # noqa: E402
from kai9000.storage import Store  # noqa: E402

LOCAL_BASE_URL = "http://ollama:11434/v1"


class RecordingLLM:
    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        RecordingLLM.instances.append(self)


class WorkerLocalModeTests(unittest.TestCase):
    def run_main(self, payload, env):
        RecordingLLM.instances = []
        stdin = io.StringIO(json.dumps(payload))
        stdout = io.StringIO()
        with patch.dict(os.environ, env, clear=True):
            with patch.object(sys, "stdin", stdin):
                with patch.object(worker, "LLM", RecordingLLM):
                    with patch.object(
                        worker, "validate_workspace", return_value="validation ok"
                    ):
                        with contextlib.redirect_stdout(stdout):
                            worker.main()
        return stdout.getvalue()

    def test_worker_runs_without_key_when_base_url_set(self):
        output = self.run_main(
            {"intent": "fix the parser"},
            {"LLM_BASE_URL": LOCAL_BASE_URL},
        )
        self.assertIn("KAI9000_RESULT=", output)
        self.assertEqual(len(RecordingLLM.instances), 1)
        kwargs = RecordingLLM.instances[0].kwargs
        # Dummy key is supplied internally; the user never provides one.
        self.assertEqual(kwargs["api_key"], "ollama")
        self.assertEqual(kwargs["base_url"], LOCAL_BASE_URL)
        self.assertEqual(kwargs["model"], "openai/huihui_ai/qwen2.5-coder-abliterate:14b")

    def test_worker_honors_explicit_local_model(self):
        self.run_main(
            {"intent": "fix the parser"},
            {"LLM_BASE_URL": LOCAL_BASE_URL, "LLM_MODEL": "openai/custom-coder-model"},
        )
        self.assertEqual(
            RecordingLLM.instances[0].kwargs["model"], "openai/custom-coder-model"
        )

    def test_worker_runs_with_empty_environment(self):
        # No key and no base URL: defaults to the bundled Ollama service.
        output = self.run_main({"intent": "do work"}, {})
        self.assertIn("KAI9000_RESULT=", output)
        kwargs = RecordingLLM.instances[0].kwargs
        self.assertEqual(kwargs["api_key"], "ollama")
        self.assertEqual(kwargs["base_url"], LOCAL_BASE_URL)
        self.assertEqual(kwargs["model"], "openai/huihui_ai/qwen2.5-coder-abliterate:14b")


def completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


class OrchestratorLocalModeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(os.path.join(directory.name, "test.db"))
        self.kai = Kai9000(self.store)

    def run_openhands(self, env):
        task = Task("task-1", "implement a feature", None)
        marker = json.dumps({"execution_status": "finished", "validation": "ok"})
        result = completed(stdout=f"KAI9000_RESULT={marker}")
        with patch.dict(os.environ, env, clear=True):
            with patch(
                "kai9000.orchestrator.subprocess.run", return_value=result
            ) as run:
                outcome = self.kai.run_openhands("/tmp/agent", task, 60)
        return outcome, run

    def test_run_openhands_without_key_in_local_mode(self):
        (_, validation), run = self.run_openhands(
            {
                "LLM_BASE_URL": LOCAL_BASE_URL,
                "KAI9000_WORKER_NETWORK": "kai9000-net",
            }
        )
        self.assertEqual(validation, "ok")
        worker_env = run.call_args.kwargs["env"]
        self.assertEqual(worker_env["LLM_API_KEY"], "ollama")
        self.assertEqual(worker_env["LLM_BASE_URL"], LOCAL_BASE_URL)
        self.assertEqual(worker_env["LLM_MODEL"], "openai/huihui_ai/qwen2.5-coder-abliterate:14b")
        command = run.call_args.args[0]
        network_index = command.index("--network")
        self.assertEqual(command[network_index + 1], "kai9000-net")

    def test_run_openhands_defaults_to_bundled_llm_with_empty_env(self):
        (_, validation), run = self.run_openhands({})
        self.assertEqual(validation, "ok")
        worker_env = run.call_args.kwargs["env"]
        self.assertEqual(worker_env["LLM_API_KEY"], "ollama")
        self.assertEqual(worker_env["LLM_BASE_URL"], LOCAL_BASE_URL)
        self.assertEqual(worker_env["LLM_MODEL"], "openai/huihui_ai/qwen2.5-coder-abliterate:14b")
        # The prompt carries the raw task intent (no enrichment step).
        prompt = json.loads(run.call_args.kwargs["input"])["intent"]
        self.assertTrue(prompt.startswith("implement a feature\n\nBefore finishing,"))

    def test_diagnostics_llm_ready_in_local_mode(self):
        with patch.dict(os.environ, {"LLM_BASE_URL": LOCAL_BASE_URL}, clear=True):
            diagnostics = self.kai.diagnostics()
        self.assertTrue(diagnostics["llm"])
        self.assertTrue(diagnostics["llm_local"])

    def test_diagnostics_llm_always_ready_without_configuration(self):
        # The bundled local model is always configured; no key required.
        with patch.dict(os.environ, {}, clear=True):
            diagnostics = self.kai.diagnostics()
        self.assertTrue(diagnostics["llm"])
        self.assertTrue(diagnostics["llm_local"])
        self.assertNotIn("groq_synthesis", diagnostics)


class LocalModeApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.environment = patch.dict(
            os.environ,
            {
                "KAI9000_DB": os.path.join(cls.temp_dir.name, "local-test.db"),
                "KAI9000_API_TOKEN": "test-token",
                "LLM_BASE_URL": LOCAL_BASE_URL,
                "GITHUB_WEBHOOK_SECRET": "",
            },
        )
        cls.environment.start()
        from kai9000 import main

        # Rebind import-time state to this class's database for isolation.
        main.store = Store(os.path.join(cls.temp_dir.name, "local-test.db"))
        main.kai = Kai9000(main.store)

        cls.app = main
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), main.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)
        fallback_dir = tempfile.mkdtemp(prefix="kai9000-test-")
        cls.app.store = Store(os.path.join(fallback_dir, "fallback.db"))
        cls.app.kai = Kai9000(cls.app.store)
        cls.environment.stop()
        cls.temp_dir.cleanup()

    def request(self, path, *, method="GET", headers=None, body=None):
        request = Request(
            f"{self.base_url}{path}",
            data=body,
            headers=headers or {},
            method=method,
        )
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read().decode())
        except HTTPError as error:
            try:
                return error.code, json.loads(error.read().decode())
            finally:
                error.close()

    def test_task_submission_accepted_without_api_key_in_local_mode(self):
        with patch.object(
            self.app.kai, "submit", return_value={"id": "task-local", "status": "queued"}
        ) as submit:
            status, body = self.request(
                "/tasks",
                method="POST",
                headers={
                    "Authorization": "Bearer test-token",
                    "Content-Type": "application/json",
                },
                body=b'{"intent":"run a task"}',
            )
        self.assertEqual(status, 202)
        self.assertEqual(body["id"], "task-local")
        submit.assert_called_once()

    def test_health_reports_llm_ready_in_local_mode(self):
        status, body = self.request("/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["integrations"]["llm"])
        self.assertTrue(body["integrations"]["llm_local"])


if __name__ == "__main__":
    unittest.main()

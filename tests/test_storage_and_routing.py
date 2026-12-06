import json
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kai9000.orchestrator import ConfigurationError, Kai9000, Task
from kai9000.storage import Store


class Kai9000Tests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(os.path.join(directory.name, "test.db"))
        self.kai = Kai9000(self.store)

    def test_intent_routing(self):
        self.assertEqual(self.kai.route_intent("deploy the application"), "deploy")
        self.assertEqual(self.kai.route_intent("run tests and validate"), "validate")
        self.assertEqual(self.kai.route_intent("fix the failing parser"), "repair")
        self.assertEqual(self.kai.route_intent("build a signup page"), "implement")
        self.assertEqual(self.kai.route_intent("investigate frameworks"), "research")

    def test_task_memory_lifecycle(self):
        self.store.add_task("task-1", "test repository", None)
        self.store.update_task("task-1", "running", attempts=1)
        task = self.store.get_task("task-1")
        self.assertEqual(task["status"], "running")
        self.assertEqual(task["attempts"], 1)
        self.store.remember("intent:task-1", {"route": "validate"})
        self.assertEqual(self.store.recall("intent:task-1")["route"], "validate")

    def test_empty_repository_checkout_is_created(self):
        task = type("Task", (), {"id": "task-local", "repository": None})()
        previous_directory = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                checkout = self.kai.clone_repository(task)
            finally:
                os.chdir(previous_directory)
        self.assertTrue(
            checkout.endswith(os.path.join("workspace", "task-local", "agent"))
        )

    def test_coolify_deploy_reports_missing_configuration(self):
        task = type("Task", (), {"id": "task-1"})()
        for name in (
            "COOLIFY_WEBHOOK_URL",
            "COOLIFY_API_URL",
            "COOLIFY_APPLICATION_UUID",
            "COOLIFY_API_TOKEN",
        ):
            os.environ.pop(name, None)
        result = self.kai.deploy(task)
        self.assertFalse(result["deployed"])
        self.assertIn("Configure COOLIFY", result["reason"])

    def test_openhands_defaults_to_bundled_llm_without_configuration(self):
        task = Task("task-1", "implement a feature", None)
        worker_result = {
            "execution_status": "finished",
            "validation": "python -m compileall -q .",
        }
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=f"KAI9000_RESULT={json.dumps(worker_result)}",
            stderr="",
        )
        with patch.dict(os.environ, {}, clear=True):
            with patch(
                "kai9000.orchestrator.subprocess.run", return_value=completed
            ) as run:
                self.kai.run_openhands("/tmp/task-1", task, 60)
        worker_env = run.call_args.kwargs["env"]
        self.assertEqual(worker_env["LLM_BASE_URL"], "http://ollama:11434/v1")
        self.assertEqual(worker_env["LLM_MODEL"], "openai/huihui_ai/qwen2.5-coder-abliterate:14b")
        self.assertEqual(worker_env["LLM_API_KEY"], "ollama")

    def test_openhands_dispatches_sdk_worker_with_workspace_and_llm_config(self):
        task = Task("task-1", "implement a feature", None)
        worker_result = {
            "execution_status": "finished",
            "validation": "python -m compileall -q .",
        }
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=f"worker output\nKAI9000_RESULT={json.dumps(worker_result)}",
            stderr="",
        )
        with patch.dict(
            os.environ,
            {
                "LLM_MODEL": "openai/huihui_ai/qwen2.5-coder-abliterate:14b",
                "KAI9000_WORKSPACE_VOLUME": "kai9000-workspace",
            },
            clear=True,
        ):
            with patch(
                "kai9000.orchestrator.subprocess.run", return_value=completed
            ) as run:
                result, validation = self.kai.run_openhands(
                    "/workspace/task-1", task, 60
                )

        command = run.call_args.args[0]
        self.assertEqual(command[-2:], ["python", "/app/kai9000/worker.py"])
        self.assertIn(
            "type=volume,source=kai9000-workspace,target=/workspace,"
            "volume-subpath=task-1/agent",
            command,
        )
        # Only the internal dummy key reaches the worker, never a real key.
        self.assertEqual(run.call_args.kwargs["env"]["LLM_API_KEY"], "ollama")
        self.assertEqual(run.call_args.kwargs["timeout"], 60)
        self.assertEqual(
            json.loads(run.call_args.kwargs["input"])["intent"],
            "implement a feature\n\nBefore finishing, run the repository's appropriate "
            "tests and validation commands, fix any failures caused by your changes, "
            "and summarize the results.",
        )
        self.assertTrue(result.stdout.startswith("worker output"))
        self.assertEqual(validation, worker_result["validation"])

    def test_repository_clone_rejects_local_file_urls(self):
        task = Task("task-1", "inspect a repository", "file:///etc/passwd")
        with self.assertRaisesRegex(ValueError, "HTTPS URL"):
            self.kai.clone_repository(task)

    def test_publish_changes_does_not_create_a_pull_request_without_changes(self):
        task = Task(
            "task-1",
            "inspect repository",
            "https://github.com/example/project.git",
            "test-token",
        )
        clean_status = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )
        with tempfile.TemporaryDirectory() as directory:
            task_workspace = os.path.join(directory, "task-1")
            repository = os.path.join(task_workspace, "repo")
            agent = os.path.join(task_workspace, "agent")
            os.makedirs(os.path.join(repository, ".git"))
            os.makedirs(agent)
            with patch(
                "kai9000.orchestrator.subprocess.run", return_value=clean_status
            ) as run:
                result = self.kai.publish_changes(agent, task)

        self.assertFalse(result["created"])
        self.assertIn("no repository changes", result["reason"])
        run.assert_called_once()

    def test_github_token_is_rejected_for_non_github_repositories(self):
        with self.assertRaisesRegex(ValueError, "only be used with github.com"):
            self.kai.submit(
                "implement a feature",
                "https://example.com/owner/project.git",
                "test-token",
            )

    def test_github_token_requires_a_repository(self):
        with self.assertRaisesRegex(ValueError, "repository is required"):
            self.kai.submit("implement a feature", github_token="test-token")


if __name__ == "__main__":
    unittest.main()

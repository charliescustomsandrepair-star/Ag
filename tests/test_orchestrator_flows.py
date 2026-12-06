import json
import os
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from kai9000.orchestrator import ConfigurationError, Kai9000, Task
from kai9000.storage import Store


def completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


class OrchestratorFlowTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(os.path.join(directory.name, "test.db"))
        self.kai = Kai9000(self.store)

    def make_task(self, intent="implement a feature", repository=None, token=None, route="implement"):
        task = Task("task-1", intent, repository, token)
        self.store.add_task(task.id, task.intent, task.repository)
        self.store.remember(f"intent:{task.id}", {"route": route, "intent": task.intent})
        return task

    # --- execute() paths -------------------------------------------------

    def test_execute_success_marks_task_succeeded(self):
        task = self.make_task()
        fake_result = completed(stdout="agent output")
        with patch.object(self.kai, "clone_repository", return_value="/tmp/agent") as clone:
            with patch.object(
                self.kai, "run_openhands", return_value=(fake_result, "validation ok")
            ) as run:
                self.kai.execute(task)
        clone.assert_called_once()
        run.assert_called_once()
        stored = self.store.get_task(task.id)
        self.assertEqual(stored["status"], "succeeded")
        self.assertEqual(stored["attempts"], 1)
        self.assertEqual(stored["result"]["validation"], "validation ok")
        self.assertEqual(stored["result"]["route"], "implement")

    def test_execute_retries_then_succeeds(self):
        task = self.make_task()
        fake_result = completed(stdout="agent output")
        with patch.object(self.kai, "clone_repository", return_value="/tmp/agent"):
            with patch.object(
                self.kai,
                "run_openhands",
                side_effect=[RuntimeError("worker exploded"), (fake_result, "ok")],
            ):
                with patch("kai9000.orchestrator.time.sleep") as sleep:
                    self.kai.execute(task)
        sleep.assert_called_once()
        stored = self.store.get_task(task.id)
        self.assertEqual(stored["status"], "succeeded")
        self.assertEqual(stored["attempts"], 2)

    def test_execute_fails_after_max_retries(self):
        task = self.make_task()
        self.kai.max_retries = 2
        with patch.object(self.kai, "clone_repository", return_value="/tmp/agent"):
            with patch.object(
                self.kai, "run_openhands", side_effect=RuntimeError("still broken")
            ):
                with patch("kai9000.orchestrator.time.sleep"):
                    self.kai.execute(task)
        stored = self.store.get_task(task.id)
        self.assertEqual(stored["status"], "failed")
        self.assertEqual(stored["attempts"], 2)
        self.assertIn("still broken", stored["result"]["error"])

    def test_execute_configuration_error_does_not_retry(self):
        task = self.make_task()
        with patch.object(self.kai, "clone_repository", return_value="/tmp/agent"):
            with patch.object(
                self.kai,
                "run_openhands",
                side_effect=ConfigurationError("no key configured"),
            ) as run:
                with patch("kai9000.orchestrator.time.sleep") as sleep:
                    self.kai.execute(task)
        run.assert_called_once()
        sleep.assert_not_called()
        stored = self.store.get_task(task.id)
        self.assertEqual(stored["status"], "failed")
        self.assertEqual(stored["attempts"], 1)

    def test_execute_publishes_pull_request_when_token_present(self):
        task = self.make_task(
            repository="https://github.com/example/project.git", token="test-token"
        )
        fake_result = completed(stdout="agent output")
        pr = {"created": True, "number": 3, "url": "https://example.test/pr/3", "branch": "kai9000/task-1"}
        with patch.object(self.kai, "clone_repository", return_value="/tmp/agent"):
            with patch.object(self.kai, "run_openhands", return_value=(fake_result, "ok")):
                with patch.object(self.kai, "publish_changes", return_value=pr) as publish:
                    self.kai.execute(task)
        publish.assert_called_once()
        stored = self.store.get_task(task.id)
        self.assertEqual(stored["status"], "succeeded")
        self.assertEqual(stored["result"]["pull_request"], pr)

    def test_execute_publish_failure_fails_task_with_partial_result(self):
        task = self.make_task(
            repository="https://github.com/example/project.git", token="test-token"
        )
        fake_result = completed(stdout="agent output")
        with patch.object(self.kai, "clone_repository", return_value="/tmp/agent"):
            with patch.object(self.kai, "run_openhands", return_value=(fake_result, "ok")):
                with patch.object(
                    self.kai, "publish_changes", side_effect=RuntimeError("push rejected")
                ):
                    self.kai.execute(task)
        stored = self.store.get_task(task.id)
        self.assertEqual(stored["status"], "failed")
        self.assertIn("push rejected", stored["result"]["error"])
        self.assertEqual(stored["result"]["partial_result"]["validation"], "ok")

    def test_execute_deploy_route_triggers_deployment(self):
        task = self.make_task(intent="deploy the application", route="deploy")
        fake_result = completed(stdout="agent output")
        with patch.object(self.kai, "clone_repository", return_value="/tmp/agent"):
            with patch.object(self.kai, "run_openhands", return_value=(fake_result, "ok")):
                with patch.object(
                    self.kai, "deploy", return_value={"deployed": True, "status": 200}
                ) as deploy:
                    self.kai.execute(task)
        deploy.assert_called_once()
        stored = self.store.get_task(task.id)
        self.assertEqual(stored["status"], "succeeded")
        self.assertTrue(stored["result"]["deployment"]["deployed"])

    # --- run_openhands() error paths --------------------------------------

    def run_worker_with_stdout(self, stdout, returncode=0):
        task = Task("task-1", "implement a feature", None)
        result = completed(stdout=stdout, returncode=returncode, stderr="boom")
        env = {"LLM_API_KEY": "test-key-not-a-real-secret"}
        with patch.dict(os.environ, env, clear=True):
            with patch.object(self.kai, "groq_enrich", return_value="prompt"):
                with patch(
                    "kai9000.orchestrator.subprocess.run", return_value=result
                ):
                    return self.kai.run_openhands("/tmp/agent", task, 60)

    def test_run_openhands_worker_nonzero_exit_raises(self):
        task = Task("task-1", "implement a feature", None)
        error = subprocess.CalledProcessError(1, ["docker"], output="", stderr="boom")
        with patch.dict(os.environ, {"LLM_API_KEY": "k"}, clear=True):
            with patch.object(self.kai, "groq_enrich", return_value="prompt"):
                with patch(
                    "kai9000.orchestrator.subprocess.run", side_effect=error
                ):
                    with self.assertRaisesRegex(RuntimeError, "OpenHands worker failed"):
                        self.kai.run_openhands("/tmp/agent", task, 60)

    def test_run_openhands_missing_result_marker_raises(self):
        with self.assertRaisesRegex(RuntimeError, "without a validation result"):
            self.run_worker_with_stdout("no marker here")

    def test_run_openhands_invalid_result_json_raises(self):
        with self.assertRaisesRegex(RuntimeError, "invalid result data"):
            self.run_worker_with_stdout("KAI9000_RESULT=not-json")

    def test_run_openhands_non_finished_status_raises(self):
        marker = json.dumps({"execution_status": "error", "validation": "x"})
        with self.assertRaisesRegex(RuntimeError, "did not report successful validation"):
            self.run_worker_with_stdout(f"KAI9000_RESULT={marker}")

    def test_run_openhands_rejects_invalid_workspace_volume(self):
        task = Task("task-1", "implement a feature", None)
        env = {"LLM_API_KEY": "k", "KAI9000_WORKSPACE_VOLUME": "bad volume!"}
        with patch.dict(os.environ, env, clear=True):
            with patch.object(self.kai, "groq_enrich", return_value="prompt"):
                with self.assertRaisesRegex(ConfigurationError, "WORKSPACE_VOLUME"):
                    self.kai.run_openhands("/tmp/agent", task, 60)

    # --- publish_changes() PR flow ----------------------------------------

    def make_publish_dirs(self, directory):
        task_workspace = os.path.join(directory, "task-1")
        repository = os.path.join(task_workspace, "repo")
        agent = os.path.join(task_workspace, "agent")
        os.makedirs(os.path.join(repository, ".git"))
        os.makedirs(agent)
        with open(os.path.join(agent, "changed.py"), "w", encoding="utf-8") as handle:
            handle.write("print('hi')\n")
        return repository, agent

    def test_publish_changes_creates_pull_request(self):
        task = Task(
            "task-1",
            "fix the parser",
            "https://github.com/example/project.git",
            "test-token",
        )
        runs = [
            completed(stdout=" M changed.py\n"),  # git status
            completed(),  # git add
            completed(returncode=1),  # git diff --cached --quiet (changes staged)
            completed(),  # git commit
            completed(),  # git push
        ]
        pr_response = MagicMock()
        pr_response.read.return_value = json.dumps(
            {"number": 7, "html_url": "https://github.com/example/project/pull/7"}
        ).encode()
        pr_response.__enter__ = MagicMock(return_value=pr_response)
        pr_response.__exit__ = MagicMock(return_value=False)
        with tempfile.TemporaryDirectory() as directory:
            _, agent = self.make_publish_dirs(directory)
            with patch(
                "kai9000.orchestrator.subprocess.run", side_effect=runs
            ) as run:
                with patch(
                    "kai9000.orchestrator.urllib.request.urlopen",
                    return_value=pr_response,
                ) as urlopen:
                    result = self.kai.publish_changes(agent, task)
        self.assertTrue(result["created"])
        self.assertEqual(result["number"], 7)
        self.assertEqual(result["branch"], "kai9000/task-1")
        push_call = run.call_args_list[-1]
        self.assertIn("push", push_call.args[0])
        self.assertNotIn("test-token", " ".join(push_call.args[0]))
        self.assertIn("GIT_CONFIG_VALUE_0", push_call.kwargs["env"])
        request = urlopen.call_args.args[0]
        self.assertEqual(
            request.full_url, "https://api.github.com/repos/example/project/pulls"
        )
        body = json.loads(request.data.decode())
        self.assertEqual(body["head"], "kai9000/task-1")
        self.assertEqual(body["base"], "main")

    def test_publish_changes_no_commit_ready_changes(self):
        task = Task(
            "task-1",
            "fix the parser",
            "https://github.com/example/project.git",
            "test-token",
        )
        runs = [
            completed(stdout=" M changed.py\n"),  # git status
            completed(),  # git add
            completed(returncode=0),  # git diff --cached --quiet (nothing staged)
        ]
        with tempfile.TemporaryDirectory() as directory:
            _, agent = self.make_publish_dirs(directory)
            with patch("kai9000.orchestrator.subprocess.run", side_effect=runs):
                result = self.kai.publish_changes(agent, task)
        self.assertFalse(result["created"])
        self.assertIn("no commit-ready changes", result["reason"])

    def test_publish_changes_requires_trusted_git_metadata(self):
        task = Task(
            "task-1",
            "fix the parser",
            "https://github.com/example/project.git",
            "test-token",
        )
        with tempfile.TemporaryDirectory() as directory:
            agent = os.path.join(directory, "task-1", "agent")
            os.makedirs(agent)
            with self.assertRaisesRegex(RuntimeError, "metadata is missing"):
                self.kai.publish_changes(agent, task)

    def test_publish_changes_rejects_non_github_repository(self):
        task = Task(
            "task-1",
            "fix the parser",
            "https://example.com/owner/project.git",
            "test-token",
        )
        with self.assertRaisesRegex(ConfigurationError, "github.com"):
            self.kai.publish_changes("/tmp/agent", task)

    def test_publish_changes_rejects_malformed_repository_path(self):
        task = Task(
            "task-1",
            "fix the parser",
            "https://github.com/only-owner",
            "test-token",
        )
        with self.assertRaisesRegex(ValueError, "owner and repository"):
            self.kai.publish_changes("/tmp/agent", task)

    # --- clone_repository() -------------------------------------------------

    def test_clone_repository_clones_and_copies_without_git_metadata(self):
        task = Task(
            "task-1",
            "inspect repository",
            "https://github.com/example/project.git",
            "test-token",
        )

        def fake_clone(command, **kwargs):
            checkout = command[-1]
            os.makedirs(os.path.join(checkout, ".git"))
            with open(os.path.join(checkout, "README.md"), "w", encoding="utf-8") as handle:
                handle.write("hello\n")
            return completed()

        previous_directory = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                with patch(
                    "kai9000.orchestrator.subprocess.run", side_effect=fake_clone
                ) as run:
                    agent_workspace = self.kai.clone_repository(task)
            finally:
                os.chdir(previous_directory)
            self.assertTrue(os.path.isfile(os.path.join(agent_workspace, "README.md")))
            self.assertFalse(os.path.exists(os.path.join(agent_workspace, ".git")))
            command = run.call_args.args[0]
            self.assertEqual(command[:4], ["git", "clone", "--depth", "1"])
            self.assertNotIn("test-token", " ".join(command))
            self.assertIn("GIT_CONFIG_VALUE_0", run.call_args.kwargs["env"])

    def test_clone_repository_timeout_before_clone_raises(self):
        task = Task(
            "task-1",
            "inspect repository",
            "https://github.com/example/project.git",
        )
        previous_directory = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                with self.assertRaisesRegex(TimeoutError, "timed out before"):
                    self.kai.clone_repository(task, timeout_seconds=0)
            finally:
                os.chdir(previous_directory)

    # --- groq_enrich() ------------------------------------------------------

    def test_groq_enrich_without_key_returns_intent(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.kai.groq_enrich("do a thing"), "do a thing")

    def test_groq_enrich_returns_model_content(self):
        response = MagicMock()
        response.read.return_value = json.dumps(
            {"choices": [{"message": {"content": "  enriched task  "}}]}
        ).encode()
        response.__enter__ = MagicMock(return_value=response)
        response.__exit__ = MagicMock(return_value=False)
        with patch.dict(os.environ, {"GROQ_API_KEY": "k"}, clear=True):
            with patch(
                "kai9000.orchestrator.urllib.request.urlopen", return_value=response
            ):
                self.assertEqual(self.kai.groq_enrich("do a thing"), "enriched task")

    def test_groq_enrich_falls_back_to_intent_on_error(self):
        with patch.dict(os.environ, {"GROQ_API_KEY": "k"}, clear=True):
            with patch(
                "kai9000.orchestrator.urllib.request.urlopen",
                side_effect=OSError("network down"),
            ):
                self.assertEqual(self.kai.groq_enrich("do a thing"), "do a thing")

    # --- deploy() -----------------------------------------------------------

    def test_deploy_via_webhook(self):
        task = Task("task-1", "deploy it", None)
        response = MagicMock(status=202)
        response.__enter__ = MagicMock(return_value=response)
        response.__exit__ = MagicMock(return_value=False)
        env = {
            "COOLIFY_WEBHOOK_URL": "https://coolify.example.test/hook",
            "COOLIFY_API_TOKEN": "tok",
        }
        with patch.dict(os.environ, env, clear=True):
            with patch(
                "kai9000.orchestrator.urllib.request.urlopen", return_value=response
            ) as urlopen:
                result = self.kai.deploy(task)
        self.assertEqual(result, {"deployed": True, "status": 202})
        request = urlopen.call_args.args[0]
        self.assertEqual(json.loads(request.data.decode())["task_id"], "task-1")

    def test_deploy_via_api(self):
        task = Task("task-1", "deploy it", None)
        response = MagicMock(status=200)
        response.__enter__ = MagicMock(return_value=response)
        response.__exit__ = MagicMock(return_value=False)
        env = {
            "COOLIFY_API_URL": "https://coolify.example.test/",
            "COOLIFY_APPLICATION_UUID": "app-uuid",
            "COOLIFY_API_TOKEN": "tok",
        }
        with patch.dict(os.environ, env, clear=True):
            with patch(
                "kai9000.orchestrator.urllib.request.urlopen", return_value=response
            ) as urlopen:
                result = self.kai.deploy(task)
        self.assertEqual(result, {"deployed": True, "status": 200})
        request = urlopen.call_args.args[0]
        self.assertIn("/api/v1/deploy?uuid=app-uuid", request.full_url)

    # --- submit() validation --------------------------------------------------

    def test_submit_rejects_empty_intent(self):
        with self.assertRaisesRegex(ValueError, "intent is required"):
            self.kai.submit("   ")

    def test_submit_rejects_credentialed_repository_url(self):
        with self.assertRaisesRegex(ValueError, "credential-free HTTPS"):
            self.kai.submit("do work", "https://user:pass@github.com/owner/project.git")

    def test_submit_rejects_plain_http_repository_url(self):
        with self.assertRaisesRegex(ValueError, "credential-free HTTPS"):
            self.kai.submit("do work", "http://github.com/owner/project.git")

    # --- diagnostics ------------------------------------------------------------

    def test_diagnostics_reports_all_integrations(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch("kai9000.orchestrator.shutil.which", return_value=None):
                diagnostics = self.kai.diagnostics()
        for key in (
            "llm",
            "groq_synthesis",
            "openhands_sdk",
            "api_auth",
            "github_webhook_signature",
            "docker_cli",
            "docker_daemon",
            "coolify",
        ):
            self.assertIn(key, diagnostics)
        self.assertFalse(diagnostics["docker_cli"])
        self.assertFalse(diagnostics["docker_daemon"])


if __name__ == "__main__":
    unittest.main()

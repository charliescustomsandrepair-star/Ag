import hashlib
import hmac
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen


class WebhookAndDeployApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.environment = patch.dict(
            os.environ,
            {
                "KAI9000_DB": os.path.join(cls.temp_dir.name, "webhook-test.db"),
                "KAI9000_API_TOKEN": "test-token",
                "LLM_API_KEY": "test-key-not-a-real-secret",
                "GROQ_API_KEY": "",
                "GITHUB_WEBHOOK_SECRET": "webhook-secret",
            },
        )
        cls.environment.start()
        from kai9000 import main
        from kai9000.orchestrator import Kai9000
        from kai9000.storage import Store

        # main.store/main.kai are created at import time; another test module
        # may have imported main first with a since-deleted temp database.
        # Rebind them to this class's database for isolation.
        main.store = Store(os.path.join(cls.temp_dir.name, "webhook-test.db"))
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
        # Leave a valid, empty store behind: the import-time store may point
        # into a temp directory that another test class has already deleted.
        from kai9000.orchestrator import Kai9000
        from kai9000.storage import Store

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

    def signed_webhook(self, payload: dict, secret="webhook-secret"):
        body = json.dumps(payload).encode()
        signature = "sha256=" + hmac.new(
            secret.encode(), body, hashlib.sha256
        ).hexdigest()
        return self.request(
            "/webhooks/github",
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": signature,
            },
            body=body,
        )

    def test_webhook_with_valid_signature_submits_task(self):
        payload = {
            "head_commit": {"message": "fix the parser"},
            "repository": {
                "full_name": "example/project",
                "clone_url": "https://github.com/example/project.git",
            },
        }
        with patch.object(
            self.app.kai, "submit", return_value={"id": "task-9", "status": "queued"}
        ) as submit:
            status, body = self.signed_webhook(payload)
        self.assertEqual(status, 202)
        self.assertEqual(body["id"], "task-9")
        submit.assert_called_once_with(
            "fix the parser", "https://github.com/example/project.git"
        )

    def test_webhook_with_invalid_signature_is_rejected(self):
        payload = {
            "repository": {"clone_url": "https://github.com/example/project.git"}
        }
        status, body = self.signed_webhook(payload, secret="wrong-secret")
        self.assertEqual(status, 401)
        self.assertIn("signature", body["error"])

    def test_webhook_missing_clone_url_is_rejected(self):
        payload = {"repository": {"full_name": "example/project"}}
        status, body = self.signed_webhook(payload)
        self.assertEqual(status, 400)
        self.assertIn("clone_url", body["error"])

    def test_webhook_without_head_commit_uses_fallback_intent(self):
        payload = {
            "repository": {
                "full_name": "example/project",
                "clone_url": "https://github.com/example/project.git",
            }
        }
        with patch.object(
            self.app.kai, "submit", return_value={"id": "task-10", "status": "queued"}
        ) as submit:
            status, _ = self.signed_webhook(payload)
        self.assertEqual(status, 202)
        submit.assert_called_once_with(
            "Validate push to repository example/project",
            "https://github.com/example/project.git",
        )

    def test_task_submission_success_returns_202(self):
        with patch.object(
            self.app.kai, "submit", return_value={"id": "task-11", "status": "queued"}
        ) as submit:
            status, body = self.request(
                "/tasks",
                method="POST",
                headers={
                    "Authorization": "Bearer test-token",
                    "Content-Type": "application/json",
                },
                body=b'{"intent":"run a task","repository":"https://github.com/example/project.git"}',
            )
        self.assertEqual(status, 202)
        self.assertEqual(body["id"], "task-11")
        submit.assert_called_once_with(
            "run a task", "https://github.com/example/project.git", None
        )

    def test_task_submission_rejects_non_string_intent(self):
        status, body = self.request(
            "/tasks",
            method="POST",
            headers={
                "Authorization": "Bearer test-token",
                "Content-Type": "application/json",
            },
            body=b'{"intent":42}',
        )
        self.assertEqual(status, 400)
        self.assertIn("intent must be a string", body["error"])

    def test_deploy_coolify_endpoint_deploys_known_task(self):
        self.app.store.add_task("deploy-task-1", "deploy it", None)
        with patch.object(
            self.app.kai, "deploy", return_value={"deployed": True, "status": 200}
        ) as deploy:
            status, body = self.request(
                "/deploy/coolify",
                method="POST",
                headers={
                    "Authorization": "Bearer test-token",
                    "Content-Type": "application/json",
                },
                body=b'{"task_id":"deploy-task-1"}',
            )
        self.assertEqual(status, 200)
        self.assertTrue(body["deployed"])
        deploy.assert_called_once()
        self.assertEqual(deploy.call_args.args[0].id, "deploy-task-1")

    def test_deploy_coolify_unknown_task_returns_404(self):
        status, body = self.request(
            "/deploy/coolify",
            method="POST",
            headers={
                "Authorization": "Bearer test-token",
                "Content-Type": "application/json",
            },
            body=b'{"task_id":"no-such-task"}',
        )
        self.assertEqual(status, 404)
        self.assertIn("task not found", body["error"])

    def test_health_endpoint_reports_integrations(self):
        status, body = self.request("/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["service"], "kai9000")
        self.assertIn("integrations", body)


if __name__ == "__main__":
    unittest.main()

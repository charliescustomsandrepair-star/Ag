import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen


class ApiAuthenticationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.environment = patch.dict(
            os.environ,
            {
                "KAI9000_DB": os.path.join(cls.temp_dir.name, "api-test.db"),
                "KAI9000_API_TOKEN": "test-token",
                "GITHUB_WEBHOOK_SECRET": "",
            },
        )
        cls.environment.start()
        from kai9000 import main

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

    def test_task_listing_requires_bearer_token(self):
        status, _ = self.request("/tasks")
        self.assertEqual(status, 401)

        status, payload = self.request(
            "/tasks", headers={"Authorization": "Bearer test-token"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["tasks"], [])

    def test_task_submission_accepted_without_any_llm_key(self):
        # The bundled local LLM needs no API key, so submission is accepted
        # with no LLM configuration at all.
        with patch.object(
            self.app.kai, "submit", return_value={"id": "task-1", "status": "queued"}
        ) as submit:
            status, payload = self.request(
                "/tasks",
                method="POST",
                headers={
                    "Authorization": "Bearer test-token",
                    "Content-Type": "application/json",
                },
                body=b'{"intent":"run a task"}',
            )
        self.assertEqual(status, 202)
        self.assertEqual(payload["id"], "task-1")
        submit.assert_called_once()

    def test_github_webhook_fails_closed_without_a_secret(self):
        status, payload = self.request(
            "/webhooks/github",
            method="POST",
            headers={"Content-Type": "application/json"},
            body=b"{}",
        )
        self.assertEqual(status, 503)
        self.assertIn("signature verification", payload["error"])


if __name__ == "__main__":
    unittest.main()

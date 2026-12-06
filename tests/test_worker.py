import contextlib
import importlib.machinery
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


def make_module(name):
    module = types.ModuleType(name)
    module.__spec__ = importlib.machinery.ModuleSpec(name, loader=None)
    module.__path__ = []
    return module


def install_fake_sdk_modules():
    """Install lightweight stand-ins for pydantic + OpenHands SDK modules."""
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
            self.messages = []

        def send_message(self, message):
            self.messages.append(message)

        def run(self):
            return None

    class FakeLLM:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    sdk.Conversation = FakeConversation
    sdk.LLM = FakeLLM

    preset = make_module("openhands.tools.preset.default")
    preset.get_default_agent = lambda llm=None, cli_mode=False: ("agent", llm, cli_mode)

    openhands = make_module("openhands")
    tools = make_module("openhands.tools")
    preset_pkg = make_module("openhands.tools.preset")

    sys.modules.update(
        {
            "pydantic": pydantic,
            "openhands": openhands,
            "openhands.sdk": sdk,
            "openhands.tools": tools,
            "openhands.tools.preset": preset_pkg,
            "openhands.tools.preset.default": preset,
        }
    )
    return sdk, preset


install_fake_sdk_modules()

from kai9000 import worker  # noqa: E402


def completed(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


class ValidateWorkspaceTests(unittest.TestCase):
    def test_compileall_only_without_tests_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            previous = os.getcwd()
            os.chdir(directory)
            try:
                with patch.object(
                    worker.subprocess, "run", return_value=completed()
                ) as run:
                    result = worker.validate_workspace()
            finally:
                os.chdir(previous)
        self.assertEqual(result, "python -m compileall -q .")
        run.assert_called_once()

    def test_tests_directory_adds_test_command(self):
        with tempfile.TemporaryDirectory() as directory:
            os.makedirs(os.path.join(directory, "tests"))
            previous = os.getcwd()
            os.chdir(directory)
            try:
                with patch.object(
                    worker.subprocess, "run", return_value=completed()
                ) as run:
                    result = worker.validate_workspace()
            finally:
                os.chdir(previous)
        self.assertEqual(run.call_count, 2)
        self.assertIn("python -m compileall -q .", result)
        self.assertTrue(
            "pytest" in result or "unittest" in result,
            f"expected a test command in: {result}",
        )

    def test_validation_failure_raises_with_detail(self):
        with tempfile.TemporaryDirectory() as directory:
            previous = os.getcwd()
            os.chdir(directory)
            try:
                with patch.object(
                    worker.subprocess,
                    "run",
                    return_value=completed(returncode=1, stdout="syntax error here"),
                ):
                    with self.assertRaisesRegex(RuntimeError, "Validation command"):
                        worker.validate_workspace()
            finally:
                os.chdir(previous)


class WorkerMainTests(unittest.TestCase):
    def run_main(self, payload, env):
        stdin = io.StringIO(json.dumps(payload))
        stdout = io.StringIO()
        with patch.dict(os.environ, env, clear=True):
            with patch.object(sys, "stdin", stdin):
                with patch.object(worker, "validate_workspace", return_value="validation ok"):
                    with contextlib.redirect_stdout(stdout):
                        worker.main()
        return stdout.getvalue()

    def test_main_prints_result_marker(self):
        output = self.run_main(
            {"intent": "fix the parser"},
            {"LLM_API_KEY": "test-key-not-a-real-secret", "LLM_MODEL": "groq/test"},
        )
        marker = next(
            line.removeprefix("KAI9000_RESULT=")
            for line in output.splitlines()
            if line.startswith("KAI9000_RESULT=")
        )
        result = json.loads(marker)
        self.assertEqual(result["execution_status"], "finished")
        self.assertEqual(result["validation"], "validation ok")
        self.assertEqual(result["conversation_id"], "conversation-1")

    def test_main_requires_intent(self):
        with self.assertRaisesRegex(ValueError, "intent is required"):
            self.run_main({}, {"LLM_API_KEY": "k"})

    def test_main_requires_api_key(self):
        with self.assertRaisesRegex(RuntimeError, "LLM_API_KEY is required"):
            self.run_main({"intent": "do work"}, {})

    def test_main_rejects_unfinished_conversation(self):
        class ErrorState:
            id = "conversation-2"

            class execution_status:
                value = "error"

        class ErrorConversation:
            def __init__(self, agent=None, workspace=None):
                self.state = ErrorState()

            def send_message(self, message):
                pass

            def run(self):
                pass

        stdin = io.StringIO(json.dumps({"intent": "do work"}))
        with patch.dict(os.environ, {"LLM_API_KEY": "k"}, clear=True):
            with patch.object(sys, "stdin", stdin):
                with patch.object(worker, "Conversation", ErrorConversation):
                    with self.assertRaisesRegex(RuntimeError, "execution status error"):
                        worker.main()


if __name__ == "__main__":
    unittest.main()

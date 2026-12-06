import importlib.util
import json
import os
import subprocess
import sys

from pydantic import SecretStr

from openhands.sdk import Conversation, LLM
from openhands.tools.preset.default import get_default_agent


def validate_workspace() -> str:
    commands = [["python", "-m", "compileall", "-q", "."]]
    if os.path.isdir("tests"):
        if importlib.util.find_spec("pytest"):
            commands.append(["python", "-m", "pytest", "-q"])
        else:
            commands.append(["python", "-m", "unittest", "discover", "-s", "tests", "-q"])

    completed = []
    for command in commands:
        result = subprocess.run(
            command,
            check=False,
            timeout=300,
            capture_output=True,
            text=True,
        )
        if result.returncode:
            detail = (result.stdout + result.stderr).strip()[-20000:]
            raise RuntimeError(
                f"Validation command {' '.join(command)} failed:\n{detail}"
            )
        completed.append(" ".join(command))
    return "; ".join(completed)


def main() -> None:
    payload = json.loads(sys.stdin.read())
    intent = payload.get("intent")
    if not isinstance(intent, str) or not intent.strip():
        raise ValueError("task intent is required")

    api_key = os.environ.pop("LLM_API_KEY", None)
    base_url = os.environ.pop("LLM_BASE_URL", "") or None
    if not api_key and not base_url:
        raise RuntimeError(
            "LLM_API_KEY is required unless LLM_BASE_URL points to a local "
            "LLM endpoint (for example the bundled Ollama service)"
        )
    if not api_key:
        # Local OpenAI-compatible endpoints (Ollama) ignore the key, but the
        # OpenHands/LiteLLM client requires a non-empty value.
        api_key = "ollama"

    default_model = (
        "openai/qwen2.5-coder:7b" if base_url else "groq/llama-3.3-70b-versatile"
    )
    llm = LLM(
        model=os.getenv("LLM_MODEL", default_model),
        api_key=SecretStr(api_key),
        base_url=base_url,
        usage_id="kai9000",
    )
    agent = get_default_agent(llm=llm, cli_mode=True)
    conversation = Conversation(agent=agent, workspace=os.getcwd())
    conversation.send_message(intent)
    conversation.run()

    status = conversation.state.execution_status
    status_value = getattr(status, "value", str(status))
    if status_value != "finished":
        raise RuntimeError(f"OpenHands ended with execution status {status_value}")

    validation = validate_workspace()
    print(
        "KAI9000_RESULT="
        + json.dumps(
            {
                "conversation_id": str(conversation.state.id),
                "execution_status": status_value,
                "validation": validation,
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()

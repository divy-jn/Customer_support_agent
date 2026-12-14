"""Initialize SDK tracing before importing application modules."""

import os
from pathlib import Path

from dotenv import dotenv_values


def _configure_tracing_environment(env_file: Path) -> dict[str, str]:
    """Publish only tracing settings from the backend dotenv file to the SDK."""
    file_values = dotenv_values(env_file)
    for setting in (
        "TRACING", "TRACING_V2", "API_KEY", "PROJECT", "ENDPOINT",
        "WORKSPACE_ID", "HIDE_INPUTS", "HIDE_OUTPUTS",
    ):
        current, legacy = f"LANGSMITH_{setting}", f"LANGCHAIN_{setting}"
        if current in os.environ or legacy in os.environ:
            continue
        value = file_values.get(current, file_values.get(legacy))
        if value is not None:
            os.environ[current] = value

    app_environment = os.environ.get(
        "APP_ENVIRONMENT", file_values.get("APP_ENVIRONMENT") or ""
    ).strip().lower()
    modes = {}
    for side in ("inputs", "outputs"):
        current = f"LANGSMITH_HIDE_{side.upper()}"
        legacy = f"LANGCHAIN_HIDE_{side.upper()}"
        override = os.environ.get(current) or os.environ.get(legacy)
        if override:
            mode = "full" if override.strip().lower() == "false" else "hidden"
        else:
            mode = "full" if app_environment in {"development", "test"} else "redacted"
        modes[side] = mode
        # Outside the chat graph, keep the SDK fail-closed for redacted traces.
        key = legacy if legacy in os.environ and current not in os.environ else current
        os.environ[key] = "false" if mode == "full" else "true"
    return modes


CHAT_TRACE_MODES = _configure_tracing_environment(Path(__file__).resolve().parents[1] / ".env")

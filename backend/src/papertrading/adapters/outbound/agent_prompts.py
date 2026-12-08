"""Reads the built-in agent's system prompt from its versioned file (F32)."""

from pathlib import Path

from papertrading.domain.agent.builtin import PROMPT_VERSION

PROMPT_DIR = Path(__file__).resolve().parents[2] / "agent_prompts"


def load_agent_prompt(version: str = PROMPT_VERSION, directory: Path = PROMPT_DIR) -> str:
    return (directory / f"{version}.md").read_text(encoding="utf-8").strip()

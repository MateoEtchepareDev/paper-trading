"""The model adapters: one client per provider behind the ModelClient port (F32)."""

import httpx

from papertrading.adapters.outbound.model.anthropic import AnthropicClient
from papertrading.adapters.outbound.model.ollama import OllamaClient
from papertrading.adapters.outbound.model.openai_compat import OpenAICompatClient
from papertrading.application.ports import ModelClient


def make_client(
    provider: str,
    base_url: str,
    model: str,
    api_key: str | None,
    context: int,
    temperature: float,
    timeout_s: float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ModelClient:
    if provider == "ollama":
        return OllamaClient(
            base_url, model, context, temperature, timeout_s, transport, api_key=api_key
        )
    if provider == "openai_compatible":
        return OpenAICompatClient(base_url, model, api_key, temperature, timeout_s, transport)
    if provider == "anthropic":
        return AnthropicClient(base_url, model, api_key, temperature, timeout_s, transport)
    raise ValueError(f"unknown provider {provider}")

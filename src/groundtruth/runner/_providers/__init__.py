"""Model adapters behind one interface: start a conversation, request turns, add tool results."""

from collections.abc import Callable

from . import _anthropic, _google, _ollama, _openai
from ._base import ToolCall, ToolResult, Turn
from ._ollama import OllamaClient

ADAPTERS = {
    "anthropic": _anthropic.AnthropicProvider,
    "openai": _openai.OpenAIProvider,
    "google": _google.GoogleProvider,
    "ollama": _ollama.OllamaProvider,
}

# provider -> (model record, API key or None) -> SDK client. Building a client makes no request.
CLIENT_FACTORIES: dict[str, Callable] = {
    "anthropic": _anthropic.make_client,
    "openai": _openai.make_client,
    "google": _google.make_client,
    "ollama": _ollama.make_client,
}


def make_provider(record: dict, client):
    try:
        adapter = ADAPTERS[record["provider"]]
    except KeyError:
        raise ValueError(f"Unknown provider {record['provider']!r}") from None
    return adapter(record, client)


__all__ = ["CLIENT_FACTORIES", "OllamaClient", "ToolCall", "ToolResult", "Turn", "make_provider"]

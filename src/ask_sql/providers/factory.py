"""Create providers from settings. A new provider needs a class and one entry here."""

from collections.abc import Callable

from ask_sql.config import Settings

from .base import ModelProvider
from .claude import ClaudeProvider
from .ollama import OllamaProvider


def available_providers(settings: Settings) -> dict[str, Callable[[], ModelProvider]]:
    """Providers that are configured. This does not check that they respond."""
    options: dict[str, Callable[[], ModelProvider]] = {
        "ollama": lambda: OllamaProvider(settings.ollama_model, settings.ollama_url)
    }
    if settings.anthropic_api_key:
        key = settings.anthropic_api_key.get_secret_value()
        options["claude"] = lambda: ClaudeProvider(settings.claude_model, key)
    return options


def create_provider(name: str, settings: Settings) -> ModelProvider:
    try:
        create = available_providers(settings)[name]
    except KeyError:
        raise ValueError(f"The provider {name!r} is unknown or not configured.") from None
    return create()

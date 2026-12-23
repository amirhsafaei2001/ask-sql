"""What the chat needs from a language model: one JSON object that follows a schema."""

from dataclasses import dataclass
from typing import Literal, Protocol


class ProviderError(Exception):
    """The model could not answer. The message is safe to show to users."""


class UnusableAnswer(ProviderError):
    """The model replied, but not with the requested JSON. Asking differently may help."""


@dataclass(frozen=True)
class Message:
    role: Literal["user", "assistant"]
    text: str


class ModelProvider(Protocol):
    name: str
    model: str
    is_cloud: bool  # data given to it leaves this computer

    def complete(
        self, system: str, messages: list[Message], schema: dict, *, stop: str | None = None
    ) -> dict:
        """Return an object for `schema`. Callers must still validate it.

        `stop` is text that never belongs in the answer. Weak models use it to run on forever,
        so a provider may end there; fields after that point are then missing.
        """
        ...

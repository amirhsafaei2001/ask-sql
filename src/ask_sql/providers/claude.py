"""Claude through the Anthropic API."""

import json

import anthropic

from ask_sql.text import tr

from .base import Message, ProviderError, UnusableAnswer


class ClaudeProvider:
    name = "claude"
    is_cloud = True

    def __init__(self, model: str, api_key: str, client: anthropic.Anthropic | None = None):
        self.model = model
        self._client = client or anthropic.Anthropic(api_key=api_key, timeout=120)

    def complete(
        self, system: str, messages: list[Message], schema: dict, *, stop: str | None = None
    ) -> dict:
        try:
            response = self._client.messages.create(
                model=self.model,
                max_tokens=16_000,
                # The system prompt holds the schema and stays the same for a whole chat.
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": m.role, "content": m.text} for m in messages],
                output_config={
                    "effort": "medium",
                    "format": {"type": "json_schema", "schema": schema},
                },
            )
        except anthropic.AuthenticationError:
            raise ProviderError(
                tr("کلید API کلود معتبر نیست.", "The Claude API key is not valid.")
            ) from None
        except anthropic.PermissionDeniedError:
            raise ProviderError(
                tr("کلید API به این مدل دسترسی ندارد.", "The API key has no access to this model.")
            ) from None
        except anthropic.NotFoundError:
            raise ProviderError(
                tr(f"مدل {self.model} پیدا نشد.", f"The model {self.model} was not found.")
            ) from None
        except anthropic.RateLimitError:
            raise ProviderError(
                tr(
                    "سقف درخواست کلود پر شده است؛ کمی بعد دوباره بپرسید.",
                    "The Claude rate limit is reached; ask again shortly.",
                )
            ) from None
        except anthropic.APIStatusError:
            raise ProviderError(
                tr("سرویس کلود خطا برگرداند.", "The Claude service returned an error.")
            ) from None
        except anthropic.APIConnectionError:
            raise ProviderError(
                tr("اتصال به سرویس کلود برقرار نشد.", "Could not connect to the Claude service.")
            ) from None

        if response.stop_reason == "refusal":
            raise ProviderError(
                tr(
                    "کلود از پاسخ به این درخواست خودداری کرد.",
                    "Claude declined to answer this request.",
                )
            )
        # Any other reason (length limit, failed schema) may leave invalid JSON.
        if response.stop_reason != "end_turn":
            raise UnusableAnswer(
                tr(
                    "پاسخ کلود کامل نشد؛ دوباره تلاش کنید.",
                    "Claude's answer was cut short; try again.",
                )
            )
        text = "".join(block.text for block in response.content if block.type == "text")
        try:
            answer = json.loads(text)
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            raise UnusableAnswer(
                tr("پاسخ کلود قابل‌استفاده نبود.", "Claude's answer was not usable.")
            )
        return answer

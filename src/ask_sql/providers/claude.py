"""Claude through the Anthropic API."""

import json

import anthropic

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
            raise ProviderError("کلید API کلود معتبر نیست.") from None
        except anthropic.PermissionDeniedError:
            raise ProviderError("کلید API به این مدل دسترسی ندارد.") from None
        except anthropic.NotFoundError:
            raise ProviderError(f"مدل {self.model} پیدا نشد.") from None
        except anthropic.RateLimitError:
            raise ProviderError("سقف درخواست کلود پر شده است؛ کمی بعد دوباره بپرسید.") from None
        except anthropic.APIStatusError:
            raise ProviderError("سرویس کلود خطا برگرداند.") from None
        except anthropic.APIConnectionError:
            raise ProviderError("اتصال به سرویس کلود برقرار نشد.") from None

        if response.stop_reason == "refusal":
            raise ProviderError("کلود از پاسخ به این درخواست خودداری کرد.")
        # Any other reason (length limit, failed schema) may leave invalid JSON.
        if response.stop_reason != "end_turn":
            raise UnusableAnswer("پاسخ کلود کامل نشد؛ دوباره تلاش کنید.")
        text = "".join(block.text for block in response.content if block.type == "text")
        try:
            answer = json.loads(text)
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            raise UnusableAnswer("پاسخ کلود قابل‌استفاده نبود.")
        return answer

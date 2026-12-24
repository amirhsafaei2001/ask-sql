"""Local models through Ollama."""

import json

import httpx2

from ask_sql.text import tr

from .base import Message, ProviderError, UnusableAnswer


class OllamaProvider:
    name = "ollama"
    is_cloud = False

    def __init__(self, model: str, base_url: str, timeout: float = 300):
        self.model = model
        self._client = httpx2.Client(
            base_url=base_url, timeout=httpx2.Timeout(timeout, connect=5), trust_env=False
        )

    def complete(
        self, system: str, messages: list[Message], schema: dict, *, stop: str | None = None
    ) -> dict:
        body = {
            "model": self.model,
            "stream": False,
            "format": schema,
            "keep_alive": "30m",
            "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 300},
            "messages": [
                {"role": "system", "content": system},
                *({"role": m.role, "content": m.text} for m in messages),
            ],
        }
        if stop:
            body["options"]["stop"] = [stop]
        try:
            response = self._client.post("/api/chat", json=body)
            response.raise_for_status()
            reply = response.json()
            answer = self._parse(reply["message"]["content"], reply.get("done_reason"), stop)
        except httpx2.ConnectError:
            raise ProviderError(
                tr(
                    "Ollama در دسترس نیست. برنامهٔ Ollama را اجرا کنید.",
                    "Ollama is not reachable. Start the Ollama app.",
                )
            ) from None
        except httpx2.TimeoutException:
            raise ProviderError(
                tr("پاسخ مدل محلی بیش از حد طول کشید.", "The local model took too long to answer.")
            ) from None
        except httpx2.HTTPStatusError as error:
            if error.response.status_code == 404:
                raise ProviderError(
                    tr(
                        f"مدل {self.model} در Ollama نصب نیست.",
                        f"The model {self.model} is not installed in Ollama.",
                    )
                ) from None
            raise ProviderError(tr("Ollama خطا برگرداند.", "Ollama returned an error.")) from None
        except (httpx2.HTTPError, ValueError, KeyError, TypeError):
            raise UnusableAnswer(
                tr("مدل محلی پاسخ قابل‌استفاده‌ای نداد.", "The local model gave no usable answer.")
            ) from None
        if not isinstance(answer, dict):
            raise UnusableAnswer(
                tr("مدل محلی پاسخ قابل‌استفاده‌ای نداد.", "The local model gave no usable answer.")
            )
        return answer

    @staticmethod
    def _parse(text: str, reason: str | None, stop: str | None) -> object:
        try:
            return json.loads(text)
        except ValueError:
            if not stop or reason != "stop":
                raise
        # Generation ended at the stop text, inside a string: close it.
        return json.loads(text + '"}')

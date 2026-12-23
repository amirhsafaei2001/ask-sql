"""Keep secrets out of logs."""

import logging
import re

MASK = "[REDACTED]"
PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)(?<=bearer )[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"),  # user:password in a URL
    re.compile(
        r"(?i)((?:api[_-]?key|x-api-key|password|passwd|secret|token)[\"']?\s*[:=]\s*[\"']?)"
        r"[^\s\"',;}]+"
    ),
)


def redact(text: str) -> str:
    for pattern in PATTERNS:
        text = pattern.sub(lambda m: (m.group(1) if m.lastindex else "") + MASK, text)
    return text


class RedactingFormatter(logging.Formatter):
    """Masks secrets in the final line, including arguments and tracebacks."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))

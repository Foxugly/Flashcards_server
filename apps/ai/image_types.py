"""What every image service returns and raises (`gemini`, `openai_images`)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AIImage:
    data: bytes
    model: str
    input_tokens: int
    #: Image + text + thinking, all billed as output.
    output_tokens: int


class ImageAIError(Exception):
    """`code` is the stable API code; `usage` is set when the service answered
    (billed)."""

    def __init__(self, code: str, *, usage: AIImage | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.usage = usage

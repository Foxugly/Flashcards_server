"""Record what a Claude call cost (every billed outcome)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from apps.ai.client import cache_tokens, tokens
from apps.ai.models import AIUsage


def recorder(user: Any, collection: Any, kind: str) -> Callable[[Any, str], None]:
    def record(response: Any, outcome: str) -> None:
        tokens_in, tokens_out = tokens(response)
        cache_read, cache_write = cache_tokens(response)
        AIUsage.objects.create(
            user=user,
            collection=collection,
            kind=kind,
            model=getattr(response, "model", "") or "",
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            outcome=outcome,
        )

    return record

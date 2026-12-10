"""Estimated cost of each call, from the token counts the API reports.

Prices are US dollars per million tokens, from Anthropic's published list prices. They're
estimates: your actual bill is the source of truth.
"""

from __future__ import annotations

from dataclasses import dataclass

TRIAGE_MODEL = "claude-haiku-5-5"
LEAD_MODEL = "claude-opus-5-5"


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float
    cache_write: float


PRICES: dict[str, Price] = {
    TRIAGE_MODEL: Price(input=0.10, output=0.50, cache_read=0.01, cache_write=0.125),
    LEAD_MODEL: Price(input=4.00, output=20.00, cache_read=0.20, cache_write=5.00),
    # Models Anthropic may hand a lead to when Opus 5.5 declines it (server-side fallback).
    "claude-opus-5": Price(input=5.00, output=25.00, cache_read=0.50, cache_write=6.25),
    "claude-opus-4-8": Price(input=5.00, output=25.00, cache_read=0.50, cache_write=6.25),
}


@dataclass(frozen=True)
class Usage:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    @property
    def cost_usd(self) -> float:
        # A model we don't know the price of is counted at the highest known price, so the
        # daily limit errs on the safe side.
        price = PRICES.get(self.model) or max(PRICES.values(), key=lambda p: p.output)
        return (
            self.input_tokens * price.input
            + self.output_tokens * price.output
            + self.cache_read_tokens * price.cache_read
            + self.cache_write_tokens * price.cache_write
        ) / 1_000_000

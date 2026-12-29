"""Official public Sarvam AI pricing table and INR cost estimator.

All rates are in Indian Rupees (INR), Pay-as-you-go plan, excluding GST.
Checked on 2026-12-29 against:
- https://docs.sarvam.ai/api-reference-docs/pricing
- https://www.sarvam.ai/api-pricing/

If a model's public price is not listed (for example, beta bulbul:v4-pro),
its rate is kept as None and cost is reported as null with cost_status="unknown".
Never invent prices.

Optional runtime override via SARVAM_PRICING_OVERRIDES_JSON (JSON object keyed
by model name, e.g. '{"bulbul:v4-pro": {"per_1k_chars_inr": 3.0}}').
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

PRICING_VERSION = "2026-12-29"
PRICING_SOURCE = "https://docs.sarvam.ai/api-reference-docs/pricing"
PRICING_SOURCES = (
    "https://docs.sarvam.ai/api-reference-docs/pricing",
    "https://www.sarvam.ai/api-pricing/",
)


@dataclass(frozen=True)
class ModelPricing:
    model: str
    unit: str  # "tokens" | "chars" | "minutes" | "pages" | "unknown"
    input_per_million_inr: float | None = None
    cached_input_per_million_inr: float | None = None
    output_per_million_inr: float | None = None
    per_1k_chars_inr: float | None = None
    per_minute_inr: float | None = None
    per_page_inr: float | None = None
    note: str = ""


DEFAULT_PRICING: dict[str, ModelPricing] = {
    "sarvam-105b": ModelPricing(
        model="sarvam-105b",
        unit="tokens",
        input_per_million_inr=10.0,
        cached_input_per_million_inr=0.25,
        output_per_million_inr=25.0,
        note="Serverless introductory pricing through end of 2026; reasoning tokens billed as output.",
    ),
    "embeddinggemma-2": ModelPricing(
        model="embeddinggemma-2",
        unit="tokens",
        input_per_million_inr=2.0,
        output_per_million_inr=0.0,
        note="Serverless; billed on input tokens only.",
    ),
    "sarvam-translate:v1": ModelPricing(
        model="sarvam-translate:v1",
        unit="chars",
        per_1k_chars_inr=2.0,
        note="Pay-as-you-go Translate (formal/colloquial), per 1,000 characters.",
    ),
    "text-lid": ModelPricing(
        model="text-lid",
        unit="chars",
        per_1k_chars_inr=0.35,
        note="Pay-as-you-go Language Identification, per 1,000 characters.",
    ),
    "dictate-v1-2026-11-05": ModelPricing(
        model="dictate-v1-2026-11-05",
        unit="minutes",
        per_minute_inr=0.50,
        note="Pay-as-you-go Dictate per minute (silence included); failed/degraded clips not billed.",
    ),
    "sarvam-vision-v1": ModelPricing(
        model="sarvam-vision-v1",
        unit="pages",
        per_page_inr=0.50,
        note="Pay-as-you-go Document AI: Parse, per page.",
    ),
    "bulbul:v4-pro": ModelPricing(
        model="bulbul:v4-pro",
        unit="chars",
        per_1k_chars_inr=None,
        note="Beta model; no public rate listed on docs.sarvam.ai as of 2026-12-29.",
    ),
    "bulbul:v4-flash": ModelPricing(
        model="bulbul:v4-flash",
        unit="chars",
        per_1k_chars_inr=2.0,
        note="Pay-as-you-go Bulbul v4 Flash, per 1,000 characters.",
    ),
    "bulbul:v3": ModelPricing(
        model="bulbul:v3",
        unit="chars",
        per_1k_chars_inr=3.0,
        note="Pay-as-you-go Bulbul v3, per 1,000 characters.",
    ),
}


def _load_env_overrides() -> dict[str, dict[str, Any]]:
    raw = os.environ.get("SARVAM_PRICING_OVERRIDES_JSON", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {k: v for k, v in parsed.items() if isinstance(k, str) and isinstance(v, dict)}


def _opt_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if num >= 0 else None


def get_model_pricing(model: str) -> ModelPricing | None:
    base = DEFAULT_PRICING.get(model)
    overrides = _load_env_overrides()
    override = overrides.get(model)
    if override is None:
        return base
    unit = str(override.get("unit") or (base.unit if base else "unknown"))
    return ModelPricing(
        model=model,
        unit=unit,
        input_per_million_inr=_opt_float(
            override.get("input_per_million_inr", base.input_per_million_inr if base else None)
        ),
        cached_input_per_million_inr=_opt_float(
            override.get(
                "cached_input_per_million_inr",
                base.cached_input_per_million_inr if base else None,
            )
        ),
        output_per_million_inr=_opt_float(
            override.get("output_per_million_inr", base.output_per_million_inr if base else None)
        ),
        per_1k_chars_inr=_opt_float(
            override.get("per_1k_chars_inr", base.per_1k_chars_inr if base else None)
        ),
        per_minute_inr=_opt_float(
            override.get("per_minute_inr", base.per_minute_inr if base else None)
        ),
        per_page_inr=_opt_float(
            override.get("per_page_inr", base.per_page_inr if base else None)
        ),
        note=str(override.get("note") or (base.note if base else "Env override")),
    )


def estimate_cost_inr(
    *,
    model: str,
    status: str = "ok",
    not_billed: bool = False,
    prompt_tokens: int | None = None,
    cached_prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    input_chars: int | None = None,
    audio_seconds: float | None = None,
    pages: int | None = None,
) -> tuple[float | None, str]:
    """Return (cost_inr, cost_status) where cost_status is estimated|not_billed|unknown."""
    if not_billed or status != "ok":
        return 0.0, "not_billed"

    pricing = get_model_pricing(model)
    if pricing is None:
        return None, "unknown"

    if pricing.unit == "tokens":
        if pricing.input_per_million_inr is None:
            return None, "unknown"
        if prompt_tokens is None:
            return None, "unknown"
        cached = max(0, min(prompt_tokens, cached_prompt_tokens or 0))
        uncached = max(0, prompt_tokens - cached)
        cached_rate = (
            pricing.cached_input_per_million_inr
            if pricing.cached_input_per_million_inr is not None
            else pricing.input_per_million_inr
        )
        cost = (uncached / 1_000_000.0) * pricing.input_per_million_inr
        cost += (cached / 1_000_000.0) * cached_rate
        out_rate = pricing.output_per_million_inr or 0.0
        if out_rate > 0:
            if completion_tokens is None:
                return None, "unknown"
            cost += (max(0, completion_tokens) / 1_000_000.0) * out_rate
        return round(cost, 6), "estimated"

    if pricing.unit == "chars":
        if pricing.per_1k_chars_inr is None or input_chars is None:
            return None, "unknown"
        cost = (max(0, input_chars) / 1_000.0) * pricing.per_1k_chars_inr
        return round(cost, 6), "estimated"

    if pricing.unit == "minutes":
        if pricing.per_minute_inr is None or audio_seconds is None:
            return None, "unknown"
        cost = (max(0.0, audio_seconds) / 60.0) * pricing.per_minute_inr
        return round(cost, 6), "estimated"

    if pricing.unit == "pages":
        if pricing.per_page_inr is None or pages is None:
            return None, "unknown"
        cost = max(0, pages) * pricing.per_page_inr
        return round(cost, 6), "estimated"

    return None, "unknown"

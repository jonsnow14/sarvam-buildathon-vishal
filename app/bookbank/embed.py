"""Embeddings for the index and for a later query.

EmbeddingGemma 2 does not add a task prefix. Documents use the title prefix.
Queries use the search prefix. Vectors from the API are unit length; this
module normalizes again so a cosine is a dot product.
"""

from __future__ import annotations

import math

import httpx

from app.bookbank.errors import BookBankError
from app.settings import EMBED_MODEL, Settings

EMBED_URL = "https://api.sarvam.ai/v2/embeddings"
_BATCH = 32


def document_input(title: str, text: str) -> str:
    safe_title = " ".join(title.replace("|", "/").split()) or "none"
    return f"title: {safe_title} | text: {text}"


def query_input(text: str) -> str:
    return f"task: search result | query: {text}"


def as_unit(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        raise BookBankError("empty_vector", "The embedding service returned an empty vector.", 502)
    return [value / norm for value in vector]


class SarvamEmbedder:
    def __init__(self, settings: Settings) -> None:
        self._key = settings.api_subscription_key
        self._model = settings.embed_model

    def embed_documents(self, title: str, texts: list[str]) -> list[list[float]]:
        inputs = [document_input(title, text) for text in texts]
        return self._embed(inputs)

    def embed_query(self, text: str) -> list[float]:
        vectors = self._embed([query_input(text)])
        return vectors[0]

    def _embed(self, inputs: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(inputs), _BATCH):
            batch = inputs[start : start + _BATCH]
            vectors.extend(self._post(batch))
        return vectors

    def _post(self, inputs: list[str]) -> list[list[float]]:
        try:
            response = httpx.post(
                EMBED_URL,
                headers={"api-subscription-key": self._key},
                json={"model": self._model or EMBED_MODEL, "input": inputs},
                timeout=60,
            )
        except httpx.HTTPError as exc:
            raise BookBankError(
                "embed_failed",
                "The embedding service could not be reached.",
                502,
            ) from exc
        if response.status_code != 200:
            raise BookBankError(
                "embed_failed",
                f"The embedding service returned HTTP {response.status_code}.",
                502,
            )
        payload = response.json()
        rows = payload.get("data")
        if not isinstance(rows, list) or len(rows) != len(inputs):
            raise BookBankError(
                "embed_failed",
                "The embedding service returned an unexpected body.",
                502,
            )
        ordered = sorted(rows, key=lambda row: row.get("index", 0))
        vectors: list[list[float]] = []
        for row in ordered:
            embedding = row.get("embedding")
            if not isinstance(embedding, list) or not embedding:
                raise BookBankError(
                    "embed_failed",
                    "The embedding service returned an unexpected body.",
                    502,
                )
            vectors.append(as_unit([float(value) for value in embedding]))
        return vectors

import logging
from math import isfinite
from threading import Lock
from time import perf_counter
from typing import Any

from app.core.config import Settings

logger = logging.getLogger("uvicorn.error.aurora.embedding")


class EmbeddingError(Exception):
    pass


class EmbeddingInputTooLong(EmbeddingError):
    pass


class EmbeddingService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.model: Any = None
        self.lock = Lock()

    @property
    def metadata(self) -> dict:
        return {
            "model": self.settings.embedding_model,
            "revision": self.settings.embedding_revision,
            "dimensions": self.settings.embedding_dimensions,
            "normalized": True,
            "encoding": "sentence-transformers.encode.float32.v1",
        }

    def _load(self):
        from sentence_transformers import SentenceTransformer

        return SentenceTransformer(
            self.settings.embedding_model,
            revision=self.settings.embedding_revision,
            device=self.settings.embedding_device,
            trust_remote_code=False,
        )

    def _ready_model(self):
        if self.model is None:
            model = self._load()
            dimension = getattr(model, "get_embedding_dimension", None)
            if dimension is None:
                dimension = model.get_sentence_embedding_dimension
            if dimension() != self.settings.embedding_dimensions:
                raise EmbeddingError("Embedding model dimensions do not match configuration.")
            self.model = model
        return self.model

    @staticmethod
    def _token_counts(model, texts):
        tokens = model.tokenizer(texts, truncation=False, add_special_tokens=True, verbose=False)
        return [len(ids) for ids in tokens["input_ids"]]

    def index_slices(self, texts: list[str]) -> list[list[tuple[int, int]]]:
        """Bisect overlength spans at character midpoints, as in the benchmark policy."""
        try:
            with self.lock:
                model = self._ready_model()

                def slices(text: str, start: int, end: int, count: int):
                    if count <= model.max_seq_length or not text[start:end].strip():
                        yield start, end
                        return
                    midpoint = (start + end) // 2
                    if midpoint == start:
                        raise EmbeddingInputTooLong("A single source character exceeds the model token limit.")
                    left, right = self._token_counts(model, [text[start:midpoint], text[midpoint:end]])
                    yield from slices(text, start, midpoint, left)
                    yield from slices(text, midpoint, end, right)

                return [
                    list(slices(text, 0, len(text), count))
                    for text, count in zip(texts, self._token_counts(model, texts), strict=True)
                ]
        except EmbeddingError:
            raise
        except Exception as exc:
            raise EmbeddingError("The embedding model could not tokenize document chunks.") from exc

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if any(not text.strip() for text in texts):
            raise EmbeddingError("Cannot embed blank text.")
        started = perf_counter()
        lock_ms = prepare_ms = encode_ms = None
        cold = None
        try:
            with self.lock:
                acquired = perf_counter()
                lock_ms = round((acquired - started) * 1000)
                cold = self.model is None
                model = self._ready_model()
                limit = model.max_seq_length
                if any(count > limit for count in self._token_counts(model, texts)):
                    raise EmbeddingInputTooLong(
                        f"Embedding input exceeds the model limit of {limit} tokens. "
                        "Use a shorter query or ingest the PDF with smaller chunks."
                    )
                encoding = perf_counter()
                prepare_ms = round((encoding - acquired) * 1000)
                try:
                    vectors = model.encode(
                        texts, batch_size=self.settings.embedding_batch_size,
                        normalize_embeddings=True, show_progress_bar=False, precision="float32",
                        prompt="",
                    ).tolist()
                finally:
                    encode_ms = round((perf_counter() - encoding) * 1000)
        except EmbeddingError:
            raise
        except Exception as exc:
            raise EmbeddingError("The embedding model could not load or encode the text.") from exc
        finally:
            elapsed_ms = round((perf_counter() - started) * 1000)
            if self.settings.public_demo and elapsed_ms >= 2000:
                logger.warning("public_embedding_slow total_ms=%d lock_ms=%s prepare_ms=%s encode_ms=%s "
                               "cold=%s batch=%d", elapsed_ms, lock_ms, prepare_ms, encode_ms, cold, len(texts))
        if len(vectors) != len(texts) or any(
            len(vector) != self.settings.embedding_dimensions
            or not all(isfinite(value) for value in vector)
            or not any(vector)
            for vector in vectors
        ):
            raise EmbeddingError("The embedding model returned invalid vectors.")
        return vectors

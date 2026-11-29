from collections.abc import Sequence

import httpx

from app.core.config import Settings

QDRANT_HTTP_TIMEOUT_SECONDS = 15


class VectorError(Exception):
    pass


class CollectionConflict(VectorError):
    pass


class QdrantStore:
    def __init__(self, settings: Settings, embedding: dict):
        self.client = httpx.Client(base_url=settings.qdrant_url.rstrip("/"), timeout=QDRANT_HTTP_TIMEOUT_SECONDS)
        self.path = f"/collections/{settings.qdrant_collection}"
        self.embedding = embedding
        self.experiment = settings.experiment_index
        self.vector_config = {"size": settings.embedding_dimensions, "distance": "Cosine"}

    def _request(self, method: str, path: str, *, allowed=(), **kwargs):
        try:
            response = self.client.request(method, self.path + path, **kwargs)
            if response.status_code in allowed:
                return None
            response.raise_for_status()
            return response.json()["result"]
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise VectorError("Qdrant could not complete the request.") from exc

    def ensure(self, *, create: bool = True) -> bool:
        info = self._request("GET", "", allowed=(404,))
        if info is None and create:
            self._request("PUT", "", allowed=(409,), json={
                "vectors": self.vector_config,
                "metadata": {"embedding": self.embedding, **(
                    {"experiment": self.experiment} if self.experiment is not None else {}
                )},
            })
            info = self._request("GET", "")
        if info is None:
            return False
        config = info["config"]
        vectors = config["params"].get("vectors")
        metadata = config.get("metadata") or {}
        if (
            not isinstance(vectors, dict)
            or any(vectors.get(key) != value for key, value in self.vector_config.items())
            or metadata.get("embedding") != self.embedding
            or metadata.get("experiment") != self.experiment
        ):
            raise CollectionConflict(
                "Qdrant collection settings or embedding model differ. Use a compatible collection."
            )
        return True

    @staticmethod
    def _filter(document_ids: Sequence[str]) -> dict:
        return {"must": [{"key": "document_id", "match": {"any": list(document_ids)}}]}

    def count(self, document_id: str) -> int:
        return self._request("POST", "/points/count", json={
            "filter": self._filter([document_id]), "exact": True,
        })["count"]

    def payloads(self, ids: list[str]) -> dict:
        points = self._request("POST", "/points", json={
            "ids": ids, "with_payload": True, "with_vector": False,
        })
        return {str(point["id"]): point["payload"] for point in points}

    def upsert(self, points: list[dict]) -> None:
        result = self._request("PUT", "/points?wait=true", json={"points": points})
        if result.get("status") != "completed":
            raise VectorError("Qdrant did not confirm the vector write.")

    def delete(self, document_id: str) -> None:
        result = self._request("POST", "/points/delete?wait=true", json={
            "filter": self._filter([document_id]),
        })
        if result.get("status") != "completed":
            raise VectorError("Qdrant did not confirm vector deletion.")

    def search(self, vector: list[float], ids: list[str], top_k: int, threshold: float | None):
        body = {"query": vector, "filter": self._filter(ids), "limit": top_k, "with_payload": True}
        if threshold is not None:
            body["score_threshold"] = threshold
        return self._request("POST", "/points/query", json=body)["points"]

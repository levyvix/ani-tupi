"""External anime metadata access, named by role rather than by vendor.

Exposes the ``AnimeMetadataProvider`` protocol and the concrete implementation
currently in use. Consumers depend on the protocol via ``get_metadata_provider``
so swapping the vendor only replaces the implementation class.
"""

from contextvars import ContextVar
from typing import Protocol, runtime_checkable
from urllib.parse import urlencode

import httpx
from pydantic import ValidationError

from scrapers.plugins.utils import http_get_with_retry
from models.config import settings
from models.models import AnimeMetadataEntry
from utils.logging import get_logger

__all__ = [
    "AnimeMetadataProvider",
    "JikanMetadataProvider",
    "TenraiMetadataProvider",
    "get_metadata_provider",
]

logger = get_logger(__name__)

# Tracks whether the most recent Tenrai call failed transiently (timeout/HTTP
# error/unexpected payload) rather than cleanly returning no matches. It is a
# ContextVar so concurrent title resolutions on worker threads stay isolated.
_last_search_transient_failure: ContextVar[bool | None] = ContextVar(
    "tenrai_metadata_search_transient_failure", default=None
)


def reset_last_search_status() -> None:
    """Clear the transient-failure marker before invoking a metadata provider."""
    _last_search_transient_failure.set(None)


def consume_last_search_status() -> bool | None:
    """Return and clear the transient-failure marker for the current context."""
    status = _last_search_transient_failure.get()
    _last_search_transient_failure.set(None)
    return status


@runtime_checkable
class AnimeMetadataProvider(Protocol):
    """Contract for searching external anime metadata by title."""

    def search_anime(self, query: str, limit: int = 5) -> list[AnimeMetadataEntry]:
        """Search anime by title and return validated domain entries.

        Never raises on provider failure — an unavailable provider returns an
        empty list so callers can fall back to other resolvers.
        """
        ...


# === Implementação concreta: Tenrai ===


class TenraiMetadataProvider:
    """``AnimeMetadataProvider`` backed by Tenrai's public catalogue API."""

    def __init__(
        self,
        base_url: str = "https://api.tenrai.org/v1",
        timeout: float | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout or settings.search.title_resolution_timeout_seconds

    def search_anime(self, query: str, limit: int = 5) -> list[AnimeMetadataEntry]:
        """Search anime titles on the provider and return parsed entries."""
        entries, transient_failure = self._search_anime(query, limit)
        _last_search_transient_failure.set(transient_failure)
        return entries

    def _search_anime(self, query: str, limit: int) -> tuple[list[AnimeMetadataEntry], bool]:
        url = f"{self.base_url}/anime"
        params = {"q": query, "limit": limit}
        full_url = f"{url}?{urlencode(params)}"

        try:
            response = http_get_with_retry(
                full_url,
                timeout=self.timeout,
                max_retries=1,
                backoff_base=0.25,
            )
            data = response.json()
        except httpx.HTTPStatusError as e:
            logger.warning(f"Tenrai API error: {e.response.status_code} for '{query}'")
            return [], True
        except httpx.TimeoutException:
            logger.warning(f"Tenrai API timeout for '{query}'")
            return [], True
        except Exception as exc:
            logger.warning(
                "Tenrai API request failed for '%s': %r",
                query,
                exc,
                exc_info=True,
            )
            return [], True

        if not isinstance(data, dict):
            logger.warning("Tenrai API returned a non-object payload for '%s'", query)
            return [], True
        raw_items = data.get("data")
        if not isinstance(raw_items, list):
            logger.warning(f"Tenrai API resposta inesperada. Keys: {list(data.keys())}")
            return [], True
        results: list[AnimeMetadataEntry] = []
        invalid_items = False
        for item in raw_items:
            try:
                results.append(AnimeMetadataEntry.model_validate(item))
            except (ValidationError, TypeError, ValueError) as exc:
                invalid_items = True
                logger.warning(
                    "Skipping invalid Tenrai metadata item for '%s': %r",
                    query,
                    exc,
                    exc_info=True,
                )
                continue
        return results, invalid_items and not results


_provider: AnimeMetadataProvider = TenraiMetadataProvider()


def get_metadata_provider() -> AnimeMetadataProvider:
    """Return the configured anime metadata provider."""
    return _provider


# Backward-compatible import for callers that used the former provider name.
# The implementation now targets Tenrai; it never calls the retired Jikan API.
JikanMetadataProvider = TenraiMetadataProvider

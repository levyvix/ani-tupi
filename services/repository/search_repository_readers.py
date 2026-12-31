"""Read-side queries and warnings for the anime search repository."""

from models.anime import SearchMetadata, SearchResults

__all__ = ["SearchRepositoryReadersMixin"]


def _log():
    from services.repository import search_repository

    return search_repository.logger


class SearchRepositoryReadersMixin:
    """Title and metadata readers backed by the visible search state."""

    def get_search_metadata(self, search_results: SearchResults | None = None) -> SearchMetadata:
        """Get metadata about the last search performed."""
        metadata = (
            search_results.metadata if search_results is not None else self._last_search_metadata
        )
        if not metadata:
            return SearchMetadata(
                original_query=None,
                used_query=None,
                used_words=None,
                total_words=None,
                min_words=None,
                variant_tested=None,
                variant_index=None,
                total_variants=None,
                source=None,
                timed_out_sources=[],
            )
        return SearchMetadata.model_validate(metadata)

    def _warn_if_unpopulated(self, reader_name: str) -> None:
        """Log a WARNING when a reader runs before any population step.

        Makes the previously-silent out-of-order case observable. Only fires when
        no population step has run AND no results exist; a search that ran but
        found nothing sets ``_populated`` and is therefore not flagged.
        """
        if not self._populated and not self.anime_to_urls:
            _log().warning(
                f"{reader_name}() called before any search/add/cache-load populated "
                "results; returning empty list. Ensure a population step "
                "(search_anime/add_anime/load_from_cache) runs first."
            )

    def get_anime_titles(
        self,
        filter_by_query: str | None = None,
        min_score: int | None = None,
        search_results: SearchResults | None = None,
    ) -> list[str]:
        """Get anime titles, optionally filtered by exact match to query.

        Args:
            min_score: Ignored (kept for API compatibility)
        """
        state = self._visible_state
        if search_results is None:
            self._warn_if_unpopulated("get_anime_titles")
        titles = (
            search_results.get_anime_titles()
            if search_results is not None
            else list(state.anime_to_urls.keys())
        )
        if not filter_by_query:
            return sorted(titles)
        query_lower = filter_by_query.lower()
        return sorted(title for title in titles if query_lower in title.lower())

    def get_anime_titles_with_sources(
        self,
        filter_by_query: str | None = None,
        original_query: str | None = None,
        anilist_results: list | None = None,
        search_results: SearchResults | None = None,
    ) -> list[str]:
        """Get anime titles with source indicators, ranked by relevance.

        Format: "Anime Title [source1, source2]"
        """
        state = self._visible_state
        if search_results is None:
            self._warn_if_unpopulated("get_anime_titles_with_sources")
        result_items = search_results.results if search_results is not None else None
        titles = (
            [anime.title for anime in result_items]
            if result_items is not None
            else list(state.anime_to_urls.keys())
        )

        if filter_by_query:
            titles = [t for t in titles if self._matches_filter_query(t, filter_by_query)]

        sources_by_title = None
        if result_items is not None:
            # Index once so a large result page stays O(n) instead of scanning
            # every result for every title.
            sources_by_title = {}
            for anime in result_items:
                sources_by_title.setdefault(anime.title, anime.sources)

        result = []
        for title in titles:
            source_entries = (
                sources_by_title.get(title, ())
                if sources_by_title is not None
                else state.anime_to_urls[title]
            )
            sources = {src for _, src, _ in source_entries if src != "cache"}
            sources_str = ", ".join(sorted(sources)) if sources else "cached"
            result.append((f"{title} [{sources_str}]", title))

        if anilist_results:
            result = [
                item[0]
                for item in self._rank_search_results_with_reference(
                    result, anilist_results[0].title
                )
            ]
        elif original_query and " / " in original_query:
            result = [
                item[0] for item in self._rank_search_results_with_reference(result, original_query)
            ]
        elif original_query:
            result = [item[0] for item in self._rank_search_results(result, original_query)]
        else:
            result = [item[0] for item in sorted(result, key=lambda x: x[1])]

        return result

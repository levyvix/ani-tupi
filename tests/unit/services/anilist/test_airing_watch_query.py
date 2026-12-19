from tests.fixtures.anilist import anilist_errors, graphql_response


def _entry(
    media_id: int,
    status: str = "RELEASING",
    end_date: dict | None = None,
) -> dict:
    media = {
        "id": media_id,
        "title": {"romaji": "Test", "english": "Test", "native": "T"},
        "status": status,
        "episodes": 12,
        "nextAiringEpisode": None,
    }
    if end_date is not None:
        media["endDate"] = end_date
    return {
        "status": "CURRENT",
        "progress": 3,
        "media": media,
    }


def test_empty_watching_response_is_successful_empty(anilist_client, anilist_http):
    anilist_http.enqueue(graphql_response({"MediaListCollection": {"lists": [{"entries": []}]}}))

    result = anilist_client.get_watching_releasing_entries()

    assert result.ok is True
    assert result.entries == []


def test_filters_releasing_and_deduplicates_media_ids(anilist_client, anilist_http):
    anilist_http.enqueue(
        graphql_response(
            {
                "MediaListCollection": {
                    "lists": [{"entries": [_entry(10), _entry(10), _entry(11, "FINISHED")]}]
                }
            }
        )
    )

    result = anilist_client.get_watching_releasing_entries()

    assert [entry["media"]["id"] for entry in result.entries] == [10]
    request = anilist_http.calls[0]
    assert "status: CURRENT" in request["json"]["query"]
    assert "endDate" in request["json"]["query"]


def test_keeps_finished_anime_within_grace_period(anilist_client, anilist_http):
    from datetime import UTC, datetime, timedelta

    recent = datetime.now(tz=UTC) - timedelta(days=5)
    recent_date = {"year": recent.year, "month": recent.month, "day": recent.day}
    anilist_http.enqueue(
        graphql_response(
            {
                "MediaListCollection": {
                    "lists": [
                        {
                            "entries": [
                                _entry(10, "FINISHED", end_date=recent_date),
                                _entry(
                                    11,
                                    "FINISHED",
                                    end_date={"year": 2000, "month": 1, "day": 1},
                                ),
                            ]
                        }
                    ]
                }
            }
        )
    )

    result = anilist_client.get_watching_releasing_entries()

    assert result.ok is True
    assert [entry["media"]["id"] for entry in result.entries] == [10]


def test_api_failure_is_not_returned_as_stale_or_empty_success(anilist_client, anilist_http):
    anilist_http.enqueue(anilist_errors("server unavailable"))

    result = anilist_client.get_watching_releasing_entries()

    assert result.ok is False
    assert result.error_kind == "api"
    assert result.entries == []


def test_forbidden_response_is_classified_as_authentication_failure(anilist_client, anilist_http):
    anilist_http.enqueue(anilist_errors("forbidden"))

    result = anilist_client.get_watching_releasing_entries()

    assert result.ok is False
    assert result.error_kind == "authentication"


def test_missing_authentication_is_distinct_without_api_call(anilist_client, anilist_http):
    anilist_client.token = None

    result = anilist_client.get_watching_releasing_entries()

    assert result.ok is False
    assert result.error_kind == "authentication"
    assert anilist_http.call_count == 0


def test_monitor_aliases_resolve_to_watching_releasing_query(anilist_client):
    assert (
        anilist_client.get_airing_episodes_for_watching_result
        == anilist_client.get_watching_releasing_entries
    )
    assert (
        anilist_client.get_current_releasing_watching
        == anilist_client.get_watching_releasing_entries
    )


def test_monitor_aliases_return_filtered_entries(anilist_client, anilist_http):
    for method_name in (
        "get_airing_episodes_for_watching_result",
        "get_current_releasing_watching",
    ):
        anilist_http.enqueue(
            graphql_response({"MediaListCollection": {"lists": [{"entries": [_entry(10)]}]}})
        )

        result = getattr(anilist_client, method_name)()

        assert result.ok is True
        assert [entry["media"]["id"] for entry in result.entries] == [10]

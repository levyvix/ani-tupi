# `except Exception` inventory (issue #217)

Baseline at the start of the change: **169** production matches for
`except Exception` (excluding tests and vendored skill scripts). No bare
`except:` was present. After the refactor, **136** `except Exception` handlers
remain as documented boundaries (plus the existing `BaseException` cleanup that
re-raises cancellation); every one of them logs context/traceback or re-raises.
More than 30 handlers were narrowed to specific exceptions or removed.

`utils/logging.py` now wraps loguru with a small adapter so existing
printf-style calls (`%s`, `%r`) and `exc_info=True` produce interpolated
messages and preserve exception tracebacks (`opt(exception=True)`). This keeps
the new diagnostics useful at both console and JSON log sinks.

## Narrowed or removed handlers

| Area | Change |
|---|---|
| `services/anime/search_flow.py` | Removed two redundant `except Exception: raise` handlers; season-count fallback now logs context + traceback. |
| `services/anime/playback_service.py` | Removed redundant outer handler around `search_player_from_page` (the plugin boundary already isolates errors); `probe_url_playable` now catches `httpx.HTTPError/OSError/ValueError`. |
| `services/anime/download_service.py` | Single-episode I/O error path narrowed to `OSError/ValueError`; worker and yt-dlp boundaries log context/traceback. |
| `services/anime/download_catalog.py` | Atomic JSON write narrowed to `OSError/TypeError/ValueError` and logs path. |
| `services/anime/local_anime_service.py` | Catalog load/save/delete narrowed to persistence errors (`OSError/ValueError/TypeError/KeyError`) with context. |
| `services/anime/offline_sync_service.py` | Queue load/save narrowed to `OSError/ValueError/TypeError`; sync/cleanup boundaries log entry context. |
| `services/anime/update_check_service.py` | Cache/version reads narrowed to `OSError/ValueError/TypeError`; logs path/package context. |
| `services/anime/metadata_provider.py` | Invalid provider items narrowed to `ValidationError/TypeError/ValueError`; HTTP boundary logs traceback. |
| `services/anime/title_resolution.py` | Invalid cached resolution narrowed to `ValidationError/TypeError/ValueError`; logs traceback. |
| `services/anime/airing_episodes_service.py` | Invalid cached airing entries narrowed to `ValidationError/TypeError/ValueError`. |
| `services/anime/episode_service.py` | URL validation narrowed to `httpx.HTTPError/OSError/ValueError`; legacy awaiting fallback logs traceback. |
| `services/anilist/client_auth.py` | Token file load narrowed to `OSError/ValueError/TypeError/AttributeError`; authentication/validation boundaries log context. |
| `services/manga/manga_service.py` | Plugin metadata load/save narrowed to file/JSON/payload errors; plugin boundaries remain isolated with logs. |
| `manga_scrapers/plugins/mangadex.py` | Non-network payload failures narrowed to `KeyError/TypeError/ValueError/AttributeError`. |
| `manga_scrapers/plugins/mangalivre.py`, `mugiwaras.py` | Malformed-entry skips removed silence and now log entry context/traceback. |
| `utils/pdf_converter.py` | Removed redundant `Exception` in tuple; image errors narrowed to `OSError/UnidentifiedImageError/ValueError/SyntaxError`. |
| `scrapers/plugins/animesonlineio.py` | Removed `except (httpx.HTTPError, Exception)`; redirector resolution narrowed to `httpx.HTTPError/OSError/ValueError`. |
| `scrapers/core/selenium_driver.py` | CDP/teardown/wait/fetch_json narrowed to WebDriver/OS/value errors; `SearchDeadlineExceeded` is re-raised instead of swallowed. |
| `utils/mpv/ipc_handler.py` | MPV command send narrowed to socket/OS/value errors; IPC/extractor boundaries log context. |
| `ui/anilist/recent_history_menu.py` | History load narrowed to `OSError/ValueError/TypeError`. |
| `commands/local_anime.py` | Local history read narrowed to `OSError/ValueError/TypeError`; discovery failure logs context. |
| `manga_tupi.py` | Auto-delete cleanup narrowed to `OSError`; sync/search boundaries log traceback. |

## Remaining broad boundaries (justified + logged/re-raised)

Every handler below records context with `logger.warning/debug/error/exception`
(and traceback where relevant), or wraps/re-raises the original error.

| File | Count | Classification / reason |
|---|---:|---|
| `services/anime/playback_service.py` | 8 | Plugin extraction, prefetch/source worker, optional video cache boundaries; all log URL/source/traceback. |
| `services/manga/manga_service.py` | 6 | Scraper plugin boundaries (fallback/merge/isolation) and metadata I/O; all log source/error context. |
| `services/manga/reading_flow.py` | 7 | CLI/UI interactive orchestration boundaries; warnings shown to user + traced in logs. |
| `services/manga/manga_source_selection.py` | 6 | Source fallback / AniList progress boundaries; log source + traceback. |
| `services/manga/download_service.py` | 5 | Plugin page fetch, PDF/image processing and parallel chapter worker isolation; all log chapter/page/traceback. |
| `services/anime/airing_download_scheduler.py` | 6 | State/log persistence, AniList cycle fetch and worker isolation; logs file path/anime context/traceback. |
| `services/anime/download_service.py` | 3 | Candidate discovery plugin call, worker thread isolation, yt-dlp external boundary; all log episode/traceback. |
| `services/anime/search_flow.py` | 2 | Season episode-count fallback and `BaseException` cleanup that re-raises cancellation; both log/re-raise. |
| `services/core/history_service.py` | 2 | History file recovery and AniList sync boundary; logs anime/episode + traceback. |
| `services/repository/episode_cache.py` | 2 | Optional cache read/write boundary; logs anime/plugin + traceback. |
| `services/repository/episode_repository.py` | 1 | Per-source episode worker isolation; logs source/anime + traceback. |
| `services/repository/search_repository.py` | 3 | Scraper plugin search boundary and optional search cache; logs source/query + traceback. |
| `services/repository/source_priority.py` | 3 | Best-effort preference/cooldown cache; logs anime/source + traceback. |
| `services/anilist/anilist_service.py` | 4 | External AniList/cache discovery boundaries; logs title + traceback. |
| `services/anilist/anime_operations.py` | 3 | AniList API boundary and message-based COMPLETED/limit routing. |
| `services/anilist/client_auth.py` | 2 | OAuth/network boundary; logs traceback/context. |
| `services/anilist/client_transport.py` | 1 | Viewer query network boundary; logs traceback. |
| `services/anilist/manga_operations.py` | 1 | Message-based COMPLETED handling with logged fallback. |
| `services/anime/airing_download_configuration.py` | 3 | Source search/season probe plugin boundaries; logs title/source + traceback. |
| `services/anime/airing_download_systemd.py` | 1 | Rollback boundary that restores files and re-raises; logs traceback. |
| `services/anime/airing_downloads.py` | 3 | Source search/episode plugin + binding save boundaries; logs title/source + traceback. |
| `services/anime/anilist_integration.py` | 2 | Download/delete UI flow boundaries; logs anime/source + traceback. |
| `services/anime/episode_service.py` | 1 | Awaiting-episode UI fallback for unexpected source errors; logs traceback. |
| `services/anime/metadata_provider.py` | 1 | External metadata HTTP boundary; logs query + traceback. |
| `services/anime/offline_sync_service.py` | 2 | Sync retry and local-file cleanup boundaries; logs entry context + traceback. |
| `services/anime/search_sources.py` | 1 | Background AniList discovery future; logs query + traceback. |
| `services/anime/title_resolution.py` | 2 | AniList/metadata resolver boundaries; log query + traceback. |
| `services/core/startup.py` | 1 | Background startup task isolation; logs task + traceback. |
| `utils/cache.py` | 5 | diskcache/SQLite persistence boundary; logs key + traceback and returns safe defaults. |
| `utils/video_player.py` | 3 | External MPV/IPC fallback boundary; logs playback context + traceback. |
| `utils/mpv/ipc_handler.py` | 2 | Source-switch extraction and IPC event loop isolation; logs context + traceback. |
| `utils/mpv/launcher.py` | 1 | External process launch boundary; wraps error as `OSError` with cause. |
| `utils/pdf_converter.py` | 1 | Cleanup-then-re-raise on PDF save failure; cancellation is not swallowed. |
| `utils/playback_hints.py` | 1 | Best-effort token referrer fetch; fails open and logs debug traceback. |
| `utils/manga_reader.py` | 1 | External PDF reader launch boundary; logs path + traceback. |
| `scrapers/core/selenium_driver.py` | 1 | WebDriver finalizer teardown; logs debug traceback. |
| `scrapers/plugins/utils.py` | 1 | Selenium fallback inside fetch ladder; records/logs failure reason. |
| `scrapers/plugins/animefire.py` | 5 | Plugin network/API/parse fallbacks; log URL/source + traceback; outer wrapper re-raises typed error. |
| `scrapers/plugins/animesdigital.py` | 1 | Blogger embed resolution fallback; logs URL + traceback. |
| `scrapers/plugins/animesonlinecc.py` | 2 | Blogger fallback and plugin error normalization (re-raises); logs traceback. |
| `scrapers/plugins/animesonlineio.py` | 2 | Error normalization (re-raises) and embed resolution fallback; log traceback. |
| `scrapers/plugins/anroll.py` | 2 | Plugin error normalization (re-raises) and per-player fallback; log traceback. |
| `scrapers/plugins/dattebayo.py` | 1 | Plugin error normalization that re-raises the same type; logs debug traceback. |
| `scrapers/plugins/goyabu.py` | 1 | Plugin error normalization that re-raises the same type; logs debug traceback. |
| `scrapers/plugins/otakulogia.py` | 3 | Future/season-search plugin isolation + re-raised extraction error; log traceback. |
| `manga_scrapers/loader.py` | 1 | Plugin discovery loader isolation; logs plugin + traceback. |
| `manga_scrapers/plugins/mangalivre.py` | 6 | Selenium/network retry loops and malformed-entry skips; log URL/attempt + traceback. |
| `manga_scrapers/plugins/mugiwaras.py` | 6 | Selenium/network retry loops and malformed-entry skips; log URL/attempt + traceback. |
| `commands/anime.py` | 2 | CLI download/delete confirmation boundaries; log anime/interval + traceback. |
| `commands/local_anime.py` | 2 | Discovery/cleanup fallback in local library; log title/episode + traceback. |
| `commands/update.py` | 1 | Startup update check boundary; logs traceback. |
| `ui/anilist_menus.py` | 1 | API/cache episode-count fallback; logs anime ID + traceback. |
| `plugin_manager.py` | 1 | Plugin directory scan fallback; logs traceback before using active sources. |
| `manga_tupi.py` | 2 | AniList sync and search UI boundaries; log anime + traceback. |

## Coverage

New tests in `tests/unit/test_exception_observability.py` exercise silent-path
failures for playback plugin/prefetch, download worker and candidate discovery,
airing scheduler worker, history persistence/AniList sync, manga metadata,
offline queue persistence, disk cache, search-deadline cancellation, and a
production AST guard against `except Exception: pass`.

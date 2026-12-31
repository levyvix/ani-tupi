## General Rules and Guidelines

**Best Practices for writing Python code:**

### Design Principles

- Apply the DRY principle - Don't Repeat Yourself
- Prefer composition over inheritance for more maintainable code
- Write pure functions when possible (no side effects, same output for same input)
- Follow SOLID principles for maintainable object-oriented design
- Write tests first (TDD) or alongside code development
- Use dataclasses for data containers

### Handling Complexity

- Hide implementation details behind clean interfaces
- Create abstractions that eliminate complexity for users
- Encapsulate related data and behavior in cohesive classes
- Use interfaces or abstract base classes to define contracts
- Apply dependency injection for more flexible and testable code
- Favor simple solutions over complex or clever ones
- Design for the most common use case first
- Keep component coupling loose through well-defined interfaces

### Feature Design

- Build code cleanly and modularly, with proper architecture and separation of concerns.
- Never bolt on a feature without considering how it fits the existing design.
- If a feature cannot be added naturally and cleanly, and a refactor is the better approach, stop before implementing it and explain the recommended refactor.

---

## Core Values

**Simplicity First**: Every feature should feel effortless to the user. Complex logic (incremental search, fuzzy matching, automatic syncing) runs invisibly.

**DRY Architecture**: Code is organized by *what it does*, not *where it lives*. If multiple scrapers implement `search()` → they're one pattern (plugin protocol). If multiple services fetch from APIs → they share a base class. If code repeats → extract it.

**Immutable Data Flow**: Data flows forward only. Services don't modify input; they return transformed copies. This makes debugging trivial: follow the data, not the mutations.

**Plugin Everything**: Scrapers, PDF readers, storage backends—all pluggable. New source? Create one file. Done.

**User Configuration Over Code**: Settings live in environment variables (via Pydantic config), not config files that break. Users can tune everything without touching code.

---

## CLI Usage Guide

### Basic Anime Playback

```bash
# Search and select anime interactively
ani-tupi -q "anime name"

# Search and jump to specific episode
ani-tupi -q "anime name" -e 5
```

### Advanced Options

```bash
# Select specific season (for anime with multiple seasons)
ani-tupi -q "anime name" -S 2

# Select specific season and episode
ani-tupi -q "anime name" -S 2 -e 5

# Continue from where you left off
ani-tupi -c

# Continue from specific episode (overrides history)
ani-tupi -c -e 5

# Continue from history but override to different season
ani-tupi -c -S 2

# List available sources
ani-tupi --list-sources

# Clear cache (all or specific anime)
ani-tupi --clear-cache
ani-tupi --clear-cache "anime name"
```

### Season and Episode Usage

- `-S 2` → Seleciona estação 2 (para anime com múltiplas estações)
- `-S 2 -e 5` → Estação 2, episódio 5 (pula menus)
- `-e 5` → Episódio 5 (navegação via menu para próximo/anterior disponível)
- `-e 1` → Início (episódio 1)
- `-e 100` → Erro se > total de episódios disponíveis

**Nota sobre estações**: Se um anime tem apenas uma estação, o menu de seleção é automaticamente pulado.

---

## Architecture Principles

### The Three-Tier System

1. **Commands** (CLI entry points) - Parse user intent
2. **Services** (business logic) - Coordinate plugins, cache, APIs, and persistence
3. **Plugins** (implementations) - Scrapers, readers, storage backends

Services orchestrate. They decide: "Should I search cache first?" "Should I sync to AniList?" "Which plugin should I use?"

Commands ask services questions. Services ask plugins for data. Plugins never ask anything—they're pure adapters.

**To extend**: Add a new feature? Build a service. Add a new data source? Build a plugin. Add a new command? Wire up a service call.

### Pattern: Centralized Configuration

All settings flow through `models/config.py` (Pydantic v2):

```python
from models.config import settings
cache_ttl = settings.cache_duration_hours
reader = settings.manga.pdf_reader
```

Why? User preferences persist in `~/.config/ani-tupi/settings.json`, with type validation on boot and self-documenting settings.

### Pattern: Automatic Discovery and Explicit Plugin Entry Point

Anime plugins follow a duck-typed contract; the loader does not inspect classes
or match them against a `Scraper(Protocol)` declaration.

1. `discover_plugin_names()` scans `scrapers/plugins/*.py`, excluding
   `__init__.py` and `utils.py`.
2. `load_plugins(register)` filters disabled plugins and applies configured
   priority, then registers one `LazyPlugin` proxy per selected module. It does
   not import the plugin modules during registration.
3. The proxy exposes `name` immediately. On first attribute access it imports
   the module and calls the module's `load(register)`, which creates the scraper
   instance and passes it to the supplied registration callback; the resolved
   instance is cached for later use.

Discovery is automatic; registration is explicit **inside the plugin**. No
central registry or loader edit is required. A discovered module whose import
fails or that lacks `load(register)` fails lazily on first plugin use, not
during `load_plugins(register)`. Keep shared helper modules in `scrapers/core/`
or the existing `scrapers/plugins/utils.py` so they are not treated as plugins.

See [Add a New Scraper](#add-a-new-scraper) for the required methods and entry point.

### Pattern: Repository for Plugin Access

Don't import plugins directly. Use the repository:

```python
from services.repository import rep

# After startup has loaded plugins with load_plugins(rep.register):
rep.clear_search_results()
results = rep.search_anime(query)
```

Why? Scrapers are loaded dynamically. The repository tracks which ones exist, which ones are enabled.

### Pattern: Multi-Source Title Normalization

The repository automatically deduplicates anime results from multiple sources using intelligent title normalization. This means:

**Same anime, different title formats are merged:**

```plaintext
AnimesDigital: "Anime A: Revolucao Dublado"
AnimeOnlineCC: "Anime A - Revolucao Dublado"
AnimeFireTV:   "Anime A | Revolucao Dublado"

Result: Single entry "anime a revolucao dublado [animesdigital, animesonlinecc, animefiretv]"
```

**How it works:**

- `normalize_title_for_dedup()` strips away separators (`:`, `-`, `|`, `/`), language markers (`Dublado`, `Legendado`), and season indicators
- When `add_anime()` is called, new titles are matched against existing normalized titles
- If normalized forms match, the source is appended to the existing entry
- If no match, a new entry is created

**Examples of merged titles:**

```plaintext
"Jujutsu Kaisen Season 2 Dublado" + "Jujutsu Kaisen 2nd Season"
→ "jujutsu kaisen 2 [both sources]"

"Hell's Paradise: Jigokuraku" + "Hell's Paradise - Jigokuraku"
→ "hell s paradise jigokuraku [both sources]"
```

Why? Reduces cognitive load during search. Users see one entry per anime with all available sources, not 3-4 duplicate entries with slight title variations.

### Pattern: Caching as a Wrapper

Services decide *when* to cache, not the scraper:

```python
if cache_hit := self.cache.get(key):
    return cache_hit

results = scraper.search(query)
self.cache.set(key, results, ttl=settings.cache_duration_hours)
```

Scrapers stay simple. Services control cache strategy. Cache invalidation is centralized.

### Pattern: External Tools via Adapters

MPV, PDF readers, MangaDex API—all external. Wrap them:

```python
class VideoPlayer:
    def play(self, url: str, episode_number: int) -> None:
        # IPC to MPV

class MangaReader:
    def open(self, pdf_path: str) -> None:
        # Detect installed readers, execute in priority order
```

Why? Replacing MPV = swap one class. Testing doesn't require external tools (mock them).

---

## Data Structures

Anime scraper results use Pydantic models defined in `models/anime.py` and
re-exported by `models/models.py`:

```python
from models.models import AnimeMetadata, ScrapedEpisodes

metadata = AnimeMetadata(
    title="Example Anime", url="https://example.com/anime", source="newsource"
)
episodes = ScrapedEpisodes(
    titles=["Episode 1"],
    urls=["https://example.com/anime/episode-1"],
    source="newsource",
    season=1,
)
```

`AnimeMetadata` validates non-empty title/source and HTTP(S) URLs. For
`ScrapedEpisodes`, the plugin must ensure titles and URLs have matching lengths,
URLs are absolute, and the season is positive; the model does not enforce those
constraints. The repository normalizes raw episode labels.

---

## How to Extend

### Add a New Scraper

Before implementing, read the two vendored skills: `.agents/skills/web-scraping-method/SKILL.md`
(recon, cheapest-path ladder, content validation, anti-bot, delivery) and
`.agents/skills/ani-tupi-plugin/SKILL.md` (this repository's contract, helper map,
offline tests and the mpv playback check). They are the method; the steps below are
the contract.

These instructions apply to **anime** sources. Manga sources use
`MangaScraperProtocol` and a `load()` that returns an instance; read
`manga_scrapers/loader.py` for that separate contract.

1. Read `scrapers/loader.py`, `scrapers/plugins/utils.py`, and an existing plugin
   such as `scrapers/plugins/sushianimes.py`. Inspect the target site's actual
   search, episode, and player responses before implementing extraction.
2. Create `scrapers/plugins/newsource.py`. Use a unique `name` matching the
   filename stem. The following is a contract skeleton: replace every
   `NotImplementedError` with real extraction before shipping.

```python
from threading import Event

from models.models import AnimeMetadata, ScrapedEpisodes
from scrapers.plugins.utils import load_plugin, store_player_source


class NewSourceScraper:
    name = "newsource"

    def search_anime(self, query: str) -> list[AnimeMetadata]:
        # Return metadata with title, absolute URL, source=self.name,
        # and optional params passed back to search_episodes.
        raise NotImplementedError

    def search_episodes(
        self, anime: str, url: str, params: dict | None
    ) -> list[ScrapedEpisodes]:
        # Return batches of aligned titles/URLs, source=self.name, and season.
        # URLs identify episode pages; do not mutate the repository.
        raise NotImplementedError

    def search_player_src(self, url: str, container: list, event: Event) -> None:
        # Resolve the episode page to playable URLs, best candidate first.
        # For each real candidate, call:
        # store_player_source(container, event, candidate_url)
        raise NotImplementedError


def load(register) -> None:
    load_plugin(NewSourceScraper, register)
```

3. Keep imports, construction, and `load` free of network requests and browser
   startup. The loader registers a lazy proxy and only imports the module and
   runs `load(register)` on first use; `load_plugin(NewSourceScraper, register)`
   then simply calls `register(NewSourceScraper())`. Import/construction errors
   therefore surface on first plugin resolution rather than during
   `load_plugins(register)`. Do not import services or the global repository
   from the plugin. Reuse HTTP retry helpers from `scrapers.plugins.utils`.
4. Search and episode methods return lists (`[]` for no results). Player
   extraction instead appends candidates to the supplied container and returns
   `None`; returning a URL alone is insufficient. `store_player_source` removes
   duplicates and retains insertion order. Its `event` argument is currently
   retained for compatibility, not first-result cancellation.
5. No central registration change is needed. An enabled source omitted from
   `priority_order` still loads, alphabetically after explicitly prioritized
   sources. Set an explicit priority only when justified by delivery quality.
   Check source-specific routing such as `PlaybackCoordinator._detect_source_from_url`
   if the new source needs a URL-only lookup path; discovery does not add domain
   mappings automatically.
6. Add tests in `tests/unit/test_newsource_scraper.py`. Exercise the real plugin,
   mocking HTTP/browser boundaries only. Cover metadata, empty responses,
   episode ordering and title/URL alignment, player candidate ordering and
   deduplication, and failed extraction. Test real discovery and loading too:
   assert `newsource` is in `discover_plugin_names()`, then call
   `load_plugins(instances.append, plugins=["newsource"])` and check the proxy
   name; access the required methods/attributes to resolve and verify the real
   instance. Because loading is lazy, module-import and `load(register)` errors
   only surface on first attribute access. Passing a list isolates loading; the
   discovery assertion separately proves the file is found automatically.

```bash
uv run --locked ruff check scrapers/plugins/newsource.py tests/unit/test_newsource_scraper.py
uv run --locked ruff format --check scrapers/plugins/newsource.py tests/unit/test_newsource_scraper.py
set -o pipefail
uv run --locked pytest -v tests/unit/test_newsource_scraper.py | tail -30
```

7. Verify a real search → episode list → playable video flow for the new source.
   Loading successfully or receiving HTTP 200 does not prove playback works.
   Report any live verification that could not be completed.

### Add a New Service

Most feature work belongs here. Example: adding "trending anime" feature:

1. Create `services/trending_service.py`:

```python
class TrendingService:
    def __init__(self, scrapers: list[Scraper], cache: Cache, api_client: APIClient):
        self.scrapers = scrapers
        self.cache = cache
        self.api = api_client

    def get_trending(self, language: str) -> list[AnimeMetadata]:
        # Hit API or scrape, cache result, return
        pass
```

1. In the command layer (`commands/anime.py`), instantiate and use:

```python
service = TrendingService(get_scrapers(), cache, api_client)
trending = service.get_trending("pt-br")
```

Services own the business logic. Commands own the CLI flow.

### Add a New Command

1. Create `commands/newcommand.py`:

```python
def handle_new_command(args):
    service = SomeService()
    result = service.do_something()
    render_menu(result)
```

1. Wire it in `main.py` argument parser, route to the function.

---

**Testing**:

```bash
uv run --locked pytest tests/test_anilist_authentication.py -v
```

---

## Development Workflow

### Lockfile (`uv.lock`)

- Keep `uv.lock` in version control. It is generated by `uv`; do not edit it by hand.
- Use `uv run --locked ...` for local commands so a stale lock fails instead of
  being rewritten as a side effect. Update the lock deliberately when project metadata
  changes.
- Change dependencies with `uv add`, `uv remove`, or
  `uv lock --upgrade-package <package>`, then review and commit `pyproject.toml`
  and `uv.lock` together. Use `uv lock --upgrade` only for an intentional full
  dependency upgrade.
- Release version bumps must update the project entry in `uv.lock` and stage it in
  the same version commit. The semantic-release `build_command` uses
  `uv lock --upgrade-package "$PACKAGE_NAME"` before `uv build` for this purpose.
- CI sets `UV_LOCKED=1` and runs `uv lock --check`; keep those checks so automation
  catches drift without silently fixing it.

**Quality**:

```bash
uv run --locked ruff check .                      # Lint
uv run --locked ruff format .                     # Format
uv run --locked pytest                            # Test
uv run --locked pytest -v --cov=. --cov-report=html  # Coverage (whole repo)
```

**Git hooks**:
`just hooks` (or `uv run --locked prek install`) installs prek hooks. Commits run
ruff `--fix`/format plus file hygiene; pushes run the CI checks (`uv lock --check`,
ruff, pyright, deptry, vulture, compile/import/`--help` smoke, pytest with the global
and services coverage gates). Run them by hand with `uv run --locked prek run --all-files`
or `... --stage pre-push`.

**Coverage gates**:
- **Global (repo-wide)**: total statement coverage must stay at or above **85%**.
  CI enforces it on the repo-wide pytest run via `--cov-fail-under=85`.
- **Service layer (`services/`)**: must stay at or above **80%** (from
  `fail_under = 80` in `[tool.coverage.report]`).

Check both gates locally with:

```bash
uv run --locked pytest --cov=. --cov-report=term-missing --cov-fail-under=85   # global gate
uv run --locked pytest --cov=services --cov-report=term-missing               # services gate
```

The `fail_under = 80` threshold in `pyproject.toml` only triggers when coverage is
collected (i.e. when `--cov` is passed); the repo-wide CI step overrides it with
`--cov-fail-under=85` for the global gate. A plain `uv run --locked pytest` or a
single-file run never trips a gate. New service tests must mock **only** external
boundaries (AniList GraphQL, HTTP, external tools) and use `tmp_path` for persistence
— see the shared fixtures in `tests/conftest.py` and `tests/fixtures/anilist.py`.

**Manage**:

```bash
uv add package-name                      # Add dependency
uv remove package-name                   # Remove dependency
uv lock --upgrade-package package-name   # Update one dependency
uv lock --upgrade                        # Intentionally update all
```

**Branch naming**:

- Do **not** use the `cursor/` prefix for feature branches — it interferes with version-bump commits from the release bot.
- Prefer descriptive names with conventional prefixes, e.g. `feat/anilist-sync`, `fix/scraper-timeout`, `chore/consolidate-pyright-config`.

**How to Use**:

Just write conventional commits and push to branch:

```bash
# Feature release (bumps minor: 0.2.2 → 0.3.0)
git commit -m "feat: add new capability"

# Patch release (bumps patch: 0.2.2 → 0.2.3)
git commit -m "fix: resolve issue"

# Major release (bumps major: 0.2.2 → 1.0.0)
git commit -m "feat: breaking change

BREAKING CHANGE: description of breaking change"

git push
# → CI runs → Release workflow triggers → v0.3.0 published!
```

**Never use `git commit --no-verify`.**

- Commits must pass local hooks before they are created
- If a hook fails, fix the root cause and rerun the commit
- If hooks conflict with unrelated local changes, isolate the relevant changes properly instead of bypassing verification

**Release Workflow**:

- Triggers automatically after CI passes on main branch
- Calculates next version from commit history since last release
- Creates git tag (e.g., `v0.2.0`) and GitHub Release
- Generates release notes from commit messages
- Updates CHANGELOG.md

**⚠️ Always `git pull --rebase` before pushing after a `feat:` or `fix:` commit.**
The release bot commits the version bump and CHANGELOG directly to remote, so the local branch will be behind. This is expected — just rebase and push.

**Configuration**:

- Release rules: `[tool.semantic_release]` in `pyproject.toml` (what triggers bumps)
- Workflow: `.github/workflows/release.yml` (GitHub Actions)
- Tool: `python-semantic-release` (not Node.js `semantic-release`)
- Always use conventional commits to get the correct version bump

**Troubleshooting Release Failures**:

- **Release workflow didn't trigger**: Check that CI workflow name is exactly "CI" (matches `workflow_run` trigger)
- **Version not bumped**: Ensure commits use correct conventional format (`feat:`, `fix:`, etc.)
- **Push permission error**: Ensure `GITHUB_TOKEN` has `contents: write` permission in workflow
- **"no release will be made"**: Normal for feature branches; release only happens on `master`/`main`
- **Version mismatch**: If `pyproject.toml` version diverges from latest git tag, manually update to match (`git tag -l | sort -V | tail -1`)

---

## Testing Strategy

**Principle: NO MOCKING BY DEFAULT. Use real implementations. Only mock external tools, APIs, and destructive operations.**

### The Rule

- **Start with real code**: Every test should exercise actual functions and services
- **Only mock externals**: HTTP calls, database connections, external APIs (AniList)
- **Use temp directories instead of mocking**: Never mock file operations—use `temp_dir` fixture
- **Never mock internal services**: If you're mocking a service layer or plugin, you're not testing integration

### Test Approach

- **Integration tests** with real services, plugins, and storage (NEVER mock these)
- **Mock external APIs only**: AniList GraphQL, external video providers, HTTP requests
- **Mock destructive operations**: Never delete real files—use temporary directories with auto-cleanup
- **Real plugin loading**: Load actual scrapers from `scrapers/plugins/` directory
- **Real storage**: Use temporary directories for cache/downloads (auto-cleanup via pytest fixtures)

### Refactoring Pattern

Old (excessive mocks):

```python
# Mock both scraper AND repository = no real integration testing
with patch.object(scraper, 'search') as mock_search:
    mock_search.return_value = [...]
    result = repository.search_anime("query")
```

New (real integration):

```python
# Use real repository with real scrapers, mock only external API
with patch.object(httpx.Client, "get") as mock_http:  # External API mock only
    mock_http.return_value = Mock(status_code=200, json=lambda: {...})
    result = repository.search_anime("query")  # Real scrapers, real business logic
```

Goal: 85%+ global coverage and 80%+ coverage on the service layer (business logic). CLI layer and utilities need less coverage (tested manually).

### Running Tests

Always use `uv run --locked pytest -v | tail -30` so test output stays concise.

---

## Notes for Contributors

1. **Always use `uv`**.
2. **Config in `models/config.py`**—not scattered imports.
3. **Business logic in services**—not commands or UI.
4. **Don't import plugins directly**—use the repository.
5. **Immutable data**—return new objects, never mutate input.
6. **Avoid circular imports**: commands → services → models/utils.
7. **Persist data** in `~/.local/state/ani-tupi/` (XDG standard).
8. **No hardcoded values**—use config or Pydantic models.

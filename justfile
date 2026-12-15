# ani-tupi justfile - Common development tasks

# Run ani-tupi with query
push:
  git pull --rebase && git push

@query query:
    uv run --locked ani-tupi --query "{{query}}"

# Run ani-tupi anilist menu
@anilist:
    uv run --locked ani-tupi anilist

# Run ani-tupi with continue watching
@continue:
    uv run --locked ani-tupi --continue-watching

# Clear anime search cache (query cache only)
@clear-search-cache:
    rm -rf ~/.local/state/ani-tupi/cache
    echo "✅ Search cache cleared!"

# Clear anime search cache (query cache and episode cache)
@clear-cache:
    uv run --locked ani-tupi --clear-cache
    uv run --locked scripts/clean_caches.py

# Clear entire cache directory (also clears state)
@clear-cache-full:
    rm -rf ~/.cache/ani-tugo
    rm -rf ~/.local/state/ani-tupi/cache
    echo "✅ Full cache directory removed!"

# Clear watch history
@clear-history:
    rm -f ~/.local/state/ani-tupi/history.json
    echo "✅ Watch history cleared!"

# Clear everything (cache + history + mappings)
@clear-all:
    just clear-cache-full
    just clear-history
    uv run --locked ani-tupi --clear-cache

# Run tests
@test:
    uv run --locked pytest

# Run tests in parallel (fetches pytest-xdist on demand; CI remains single-process)
@test-parallel:
    uv run --locked --with pytest-xdist pytest -n auto

# Run offline performance smoke benchmarks
@perf-smoke:
    uv run --locked python scripts/perf_smoke.py

# Run linter
@lint:
    uv run --locked ruff check .

# Format code
@format:
    uv run --locked ruff format .

# Run all static quality checks
@check:
    uv run --locked ruff check .
    uv run --locked ruff format --check .
    uv run --locked pyright
    uv run --locked deptry .
    uv run --locked vulture commands manga_scrapers models scrapers services ui utils main.py manga_tupi.py plugin_manager.py --min-confidence 90

# Install git hooks (prek)
@hooks:
    uv run --locked prek install

# Install as global CLI
@install:
    python3 install-cli.py

# Show help
@help:
    just --list

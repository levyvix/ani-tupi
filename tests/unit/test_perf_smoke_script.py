"""Tests for the offline performance smoke benchmark helpers."""

import importlib.util
import json
import runpy
import sys
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "perf_smoke.py"


def _load_perf_smoke():
    spec = importlib.util.spec_from_file_location("perf_smoke_under_test", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


perf_smoke = _load_perf_smoke()


def _valid_results():
    Result = perf_smoke.BenchmarkResult
    return [
        Result(
            "plugin_load",
            10.0,
            {"selenium_imported": False, "registered_plugins": 2},
        ),
        Result("cli_help", 20.0, {"ok": True, "returncode": 0}),
        Result(
            "search_fanout",
            30.0,
            {
                "first_partial_ms": 1.0,
                "fast_before_slow": True,
                "result_count": 2,
            },
        ),
        Result(
            "search_cache",
            0.5,
            {
                "cache_hit": True,
                "plugin_calls_after_first_search": 1,
                "plugin_calls_after_cache_hit": 1,
                "first_result_count": 1,
                "cached_result_count": 1,
            },
        ),
        Result(
            "search_empty_cache",
            0.5,
            {
                "cache_hit": False,
                "empty_result_cached": False,
                "plugin_calls_after_first_search": 1,
                "plugin_calls_after_repeat": 2,
                "result_count": 0,
            },
        ),
        Result(
            "episode_single",
            2.0,
            {"expected_episodes": 3, "loaded_episodes": 3},
        ),
        Result(
            "episode_fanout",
            40.0,
            {
                "expected_episodes": 3,
                "loaded_episodes": 3,
                "sources_loaded": 2,
            },
        ),
        Result(
            "dedup_signature",
            1.0,
            {"titles": 10, "passes": 1, "unique_signatures": 4},
        ),
        Result(
            "repository_dedup",
            1.0,
            {"input_titles": 10, "unique_entries": 4},
        ),
    ]


def test_importing_script_does_not_run_benchmarks(capsys):
    namespace = runpy.run_path(str(SCRIPT_PATH), run_name="perf_smoke_not_main")
    assert callable(namespace["main"])
    assert callable(namespace["collect_results"])
    assert capsys.readouterr().out == ""


def test_fake_search_plugin_records_queries_and_returns_fresh_list():
    anime = perf_smoke.FakeAnime("Show", "https://example.test/show", "fake")
    plugin = perf_smoke.FakeSearchPlugin("fake", results=(anime,))

    first = plugin.search_anime("query one")
    first.clear()
    second = plugin.search_anime("query two")

    assert plugin.queries == ["query one", "query two"]
    assert second == [anime]


def test_fake_episode_plugin_returns_episode_batch():
    plugin = perf_smoke.FakeEpisodePlugin("fake-ep", episode_count=2)

    batches = plugin.search_episodes("Show", "https://example.test/show", None)

    assert plugin.calls == 1
    assert len(batches) == 1
    batch = batches[0]
    assert batch.source == "fake-ep"
    assert batch.titles == ["Episódio 1", "Episódio 2"]
    assert batch.urls == [
        "https://fake-ep.example/1",
        "https://fake-ep.example/2",
    ]


def test_elapsed_ms_uses_explicit_timestamps():
    assert perf_smoke.elapsed_ms(1.0, 1.25) == pytest.approx(250.0)


def test_fake_episode_plugin_signals_after_search():
    from threading import Event

    done = Event()
    gated = Event()
    plugin = perf_smoke.FakeEpisodePlugin(
        "fake-ep",
        episode_count=1,
        wait_event=done,
        signal_event=gated,
    )
    done.set()

    batches = plugin.search_episodes("Show", "https://example.test/show", None)

    assert len(batches) == 1
    assert gated.is_set()


def test_selenium_loaded_detects_imported_module(monkeypatch):
    monkeypatch.setitem(sys.modules, "selenium", object())
    monkeypatch.setitem(sys.modules, "selenium.webdriver", object())

    assert perf_smoke.selenium_loaded() is True


def test_synthetic_titles_are_deterministic():
    first = perf_smoke.synthetic_titles()
    second = perf_smoke.synthetic_titles()

    assert first == second
    assert len(first) == 200
    assert "Jornada Estelar 1: Revolução Dublado" in first
    assert "Jornada Estelar 40 2nd Season Dublado" in first


def test_benchmark_result_as_dict_rounds_duration():
    result = perf_smoke.BenchmarkResult("sample", 1.23456, {"ok": True})

    assert result.as_dict() == {
        "name": "sample",
        "duration_ms": 1.235,
        "details": {"ok": True},
    }


def test_serialize_results_is_valid_json_and_includes_invariants():
    results = [perf_smoke.BenchmarkResult("sample", 1.23456, {"count": 2})]

    plain = json.loads(perf_smoke.serialize_results(results))
    checked = json.loads(perf_smoke.serialize_results(results, ["broken"]))

    assert plain == {
        "benchmarks": [{"name": "sample", "duration_ms": 1.235, "details": {"count": 2}}]
    }
    assert checked["invariants"] == {"ok": False, "violations": ["broken"]}


def test_format_table_renders_headers_and_sorted_details():
    results = [perf_smoke.BenchmarkResult("search_fanout", 12.3456, {"z_key": 2, "a_key": "fast"})]

    table = perf_smoke.format_table(results)

    lines = table.splitlines()
    assert lines[0].startswith("Benchmark")
    assert "Time (ms)" in lines[0]
    assert "Details" in lines[0]
    assert "search_fanout" in lines[2]
    assert "12.346" in lines[2]
    assert lines[2].endswith("a_key=fast z_key=2")


def test_format_table_handles_empty_results():
    table = perf_smoke.format_table([])
    assert table.splitlines()[0].startswith("Benchmark")


def test_validate_invariants_accepts_valid_results():
    assert perf_smoke.validate_invariants(_valid_results()) == []


def test_validate_invariants_reports_failures():
    results = _valid_results()
    by_name = {result.name: result for result in results}
    by_name["plugin_load"].details["selenium_imported"] = True
    by_name["cli_help"].details["ok"] = False
    by_name["search_fanout"].details["fast_before_slow"] = False
    by_name["search_cache"].details["cache_hit"] = False
    by_name["search_cache"].details["plugin_calls_after_cache_hit"] = 2
    by_name["search_empty_cache"].details["result_count"] = 1
    by_name["episode_single"].details["loaded_episodes"] = 0
    by_name["episode_fanout"].details["sources_loaded"] = 1
    by_name["dedup_signature"].details["unique_signatures"] = 0
    by_name["repository_dedup"].details["unique_entries"] = 0

    violations = perf_smoke.validate_invariants(results)

    assert any("selenium" in violation for violation in violations)
    assert any("--help failed" in violation for violation in violations)
    assert any("fast source did not arrive before slow" in violation for violation in violations)
    assert any("not a cache hit" in violation for violation in violations)
    assert any("called plugins again" in violation for violation in violations)
    assert any("returned unexpected results" in violation for violation in violations)
    assert any("episode_single loaded wrong" in violation for violation in violations)
    assert any("did not load both sources" in violation for violation in violations)
    assert any("no signatures" in violation for violation in violations)
    assert any("merged every synthetic title" in violation for violation in violations)


def test_validate_invariants_reports_missing_results():
    violations = perf_smoke.validate_invariants([])
    assert any("missing benchmark result: plugin_load" in item for item in violations)


def test_parse_args():
    assert perf_smoke.parse_args([]).json is False
    assert perf_smoke.parse_args([]).check is False
    args = perf_smoke.parse_args(["--json", "--check"])
    assert args.json is True
    assert args.check is True


def test_main_prints_table_and_json(monkeypatch, capsys):
    results = _valid_results()
    monkeypatch.setattr(perf_smoke, "collect_results", lambda: results)

    assert perf_smoke.main([]) == 0
    assert "plugin_load" in capsys.readouterr().out

    assert perf_smoke.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [item["name"] for item in payload["benchmarks"]] == [result.name for result in results]


def test_main_check_reports_invariant_failures(monkeypatch, capsys):
    results = _valid_results()
    results[0].details["selenium_imported"] = True
    monkeypatch.setattr(perf_smoke, "collect_results", lambda: results)

    assert perf_smoke.main(["--check"]) == 1
    output = capsys.readouterr().out
    assert "Invariant failures:" in output
    assert "selenium" in output


def test_main_check_accepts_valid_results(monkeypatch, capsys):
    monkeypatch.setattr(perf_smoke, "collect_results", lambda: _valid_results())

    assert perf_smoke.main(["--check"]) == 0
    assert "Invariants: OK" in capsys.readouterr().out


def test_run_plugin_load_registers_real_plugins(monkeypatch):
    monkeypatch.setattr(perf_smoke, "selenium_loaded", lambda: False)

    result = perf_smoke.run_plugin_load()

    assert result.name == "plugin_load"
    assert result.duration_ms >= 0
    assert result.details["discovered_plugins"] >= result.details["registered_plugins"] > 0
    assert result.details["selenium_imported"] is False


def test_run_cli_help_runs_main_help():
    result = perf_smoke.run_cli_help(timeout=15)

    assert result.name == "cli_help"
    assert result.duration_ms >= 0
    assert result.details == {"returncode": 0, "ok": True}


def test_run_search_fanout_is_coordinated_and_deterministic():
    result = perf_smoke.run_search_fanout()

    assert result.name == "search_fanout"
    assert result.duration_ms >= 0
    assert result.details["fast_before_slow"] is True
    assert result.details["first_partial_titles"] == ["Fast Show"]
    assert result.details["first_partial_ms"] is not None
    assert result.details["result_count"] == 2
    assert set(result.details["result_titles"]) == {"Fast Show", "Slow Show"}
    assert set(result.details["completed_sources"]) == {"fast", "slow"}


def test_run_search_cache_and_empty_query_results():
    cached = perf_smoke.run_search_cache()
    empty = perf_smoke.run_empty_query_cache()

    assert cached.name == "search_cache"
    assert cached.details["cache_hit"] is True
    assert cached.details["first_result_count"] == 1
    assert cached.details["cached_result_count"] == 1
    assert cached.details["plugin_calls_after_first_search"] == 1
    assert cached.details["plugin_calls_after_cache_hit"] == 1

    assert empty.name == "search_empty_cache"
    assert empty.details["result_count"] == 0
    assert empty.details["plugin_calls_after_first_search"] >= 1
    assert (
        empty.details["plugin_calls_after_repeat"]
        >= empty.details["plugin_calls_after_first_search"]
    )


def test_run_episode_loading_uses_sources():
    results = perf_smoke.run_episode_loading()

    by_name = {result.name: result for result in results}
    assert set(by_name) == {"episode_single", "episode_fanout"}
    assert by_name["episode_single"].details == {
        "expected_episodes": 3,
        "loaded_episodes": 3,
    }
    assert by_name["episode_fanout"].details == {
        "expected_episodes": 3,
        "loaded_episodes": 3,
        "sources_loaded": 2,
    }


def test_run_dedup_benchmarks_reports_synthetic_counts():
    results = perf_smoke.run_dedup_benchmarks()

    by_name = {result.name: result for result in results}
    assert set(by_name) == {
        "title_normalize",
        "dedup_signature",
        "repository_dedup",
    }
    assert by_name["title_normalize"].details == {"titles": 200, "passes": 10}
    assert by_name["dedup_signature"].details["unique_signatures"] > 0
    assert by_name["repository_dedup"].details["input_titles"] == 200
    assert by_name["repository_dedup"].details["unique_entries"] > 0
    for result in results:
        assert result.duration_ms >= 0


def test_collect_results_runs_all_benchmarks(monkeypatch):
    monkeypatch.setattr(perf_smoke, "selenium_loaded", lambda: False)

    results = perf_smoke.collect_results()

    names = [result.name for result in results]
    assert names == [
        "plugin_load",
        "cli_help",
        "search_fanout",
        "search_cache",
        "search_empty_cache",
        "episode_single",
        "episode_fanout",
        "title_normalize",
        "dedup_signature",
        "repository_dedup",
    ]
    assert perf_smoke.validate_invariants(results) == []

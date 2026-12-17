import json
from threading import Event
from urllib.parse import parse_qs

import httpx
import pytest

from scrapers.loader import discover_plugin_names, load_plugins
from services.anime.playback_coordinator import PlaybackCoordinator

BASE = "https://anibunker.com"
SERIES = BASE + "/anime/naruto"
EP = SERIES + "-episodio-1-legendado"
CARD = """
<a href="/anime/naruto">
    <div class="perfil--content" title="Naruto">
        <div class="perfil--info"><h3>Naruto</h3></div>
    </div>
</a>
"""
EPISODES = """
<div class="eps-display">
<a href="/anime/naruto-episodio-10-legendado"><div class="ep_number">10</div></a>
<a href="/anime/naruto-episodio-2-legendado"><div class="ep_number">2</div></a>
</div>
"""
PAGES = """
<input id='idContent' type="hidden" value="2287">
<input id='subtitled' type="hidden" value="1">
<input id="vpp" type="hidden" value="30">
<div id="pagination"><select title="pages">
<option value="1">Página 1</option><option value="2">Página 2</option>
</select></div>
"""
PLAYER = """
<div class="video-area" id="videoContainer" border="0" data-video-id="29894"></div>
<button data-player-id="url_hd">HD+</button>
<button data-player-id="native">Nativo</button>
<button data-player-id="url_hd_2">HD 2</button>
<button data-player-id="url_hd_3">HD 3</button>
"""


@pytest.fixture
def source():
    instances = []
    load_plugins(instances.append, plugins=["anibunker"])
    return instances[0]


@pytest.fixture
def responses(monkeypatch):
    queue = []

    def request(self, method, url, **kwargs):
        expected, body = queue.pop(0)
        assert (method, url) == expected
        if callable(body):
            body = body(kwargs)
        if isinstance(body, Exception):
            raise body
        if isinstance(body, str):
            return httpx.Response(200, request=httpx.Request(method, url), text=body)
        return httpx.Response(200, request=httpx.Request(method, url), json=body)

    monkeypatch.setattr(httpx.Client, "request", request)
    yield queue
    assert not queue


def test_discovery(source):
    assert "anibunker" in discover_plugin_names()
    assert source.name == "anibunker"
    assert PlaybackCoordinator({})._detect_source_from_url(EP) == source.name
    for name in ("search_anime", "search_episodes", "search_player_src"):
        assert callable(getattr(source, name))


def test_search_and_dubbed_episodes(source, responses):
    def dubbed(kwargs):
        assert kwargs["data"] == "type=0"
        return EPISODES.replace("legendado", "dublado")

    responses.extend(
        [
            (
                ("GET", BASE + "/search?q=Naruto"),
                CARD * 2 + '<a href="/anime/x"><div class="perfil--content"></div></a>',
            ),
            (("POST", SERIES), dubbed),
        ]
    )
    (anime,) = source.search_anime("Naruto Dublado")
    assert (anime.title, anime.url, anime.source) == ("Naruto", SERIES, "anibunker")
    (batch,) = source.search_episodes(anime.title, anime.url, anime.params)
    assert batch.titles == ["2", "10"]
    assert batch.urls == [SERIES + f"-episodio-{i}-dublado" for i in (2, 10)]
    assert (batch.source, batch.season) == ("anibunker", 1)


@pytest.mark.parametrize("body", ["", "<h1>Cloudflare</h1>", httpx.HTTPError("offline")])
def test_misses(source, responses, body):
    responses.extend([(("GET", url), body) for url in (BASE + "/search?q=a%26b", SERIES, EP)])
    assert source.search_anime("a&b") == []
    assert source.search_episodes("", SERIES, None) == []
    candidates = []
    assert source.search_player_src(EP, candidates, Event()) is None
    assert not candidates


def test_pagination(source, responses):
    def episodes(kwargs):
        assert kwargs["json"] == dict(id="2287", subtitled="1", currentPG=1, vpp="60", order="1")
        return [
            {"number": 31},
            {"number": 1128.5},
            {"number": 1},
            {"number": 1},
            {},
            {"number": "bad"},
        ]

    responses.extend(
        [(("GET", SERIES), EPISODES + PAGES), (("POST", BASE + "/php/geteps.php"), episodes)]
    )
    (batch,) = source.search_episodes("", SERIES, None)
    assert batch.titles == ["1", "2", "10", "31"]
    assert batch.urls == [SERIES + f"-episodio-{i}-legendado" for i in batch.titles]


def test_invalid_pagination_keeps_visible_episodes(source, responses):
    responses.extend(
        [(("GET", SERIES), EPISODES + PAGES), (("POST", BASE + "/php/geteps.php"), "login")]
    )
    (batch,) = source.search_episodes("", SERIES, None)
    assert batch.titles == ["2", "10"]


def test_player(source, responses):
    native = "https://example.org/videoplayback?expire=1"
    hd = "https://example.org/video.mp4"

    def loader(kwargs):
        data = parse_qs(kwargs["data"])
        assert data["video_id"] == ["29894"]
        assert data["user_agent"] == [kwargs["headers"]["User-Agent"]]
        assert kwargs["headers"]["Referer"] == EP
        return {
            "success": True,
            "url": {
                "native": native,
                "url_hd": hd,
                "url_hd_2": hd,
                "url_hd_3": "https://sendvid.com/embed/id",
            }[data["player_id"][0]],
        }

    responses.append((("GET", EP), PLAYER))
    responses.extend([(("POST", BASE + "/php/loader.php"), loader)] * 4)
    candidates = []
    source.search_player_src(EP, candidates, Event())
    assert candidates == [native, hd]


def test_no_media(source, responses):
    responses.append((("GET", EP), PLAYER))
    responses.extend(
        [
            (("POST", BASE + "/php/loader.php"), body)
            for body in [
                httpx.HTTPError("failed"),
                {"success": False, "url": "https://example.org/ad.mp4"},
                [],
                "invalid",
            ]
        ]
    )
    candidates = []
    source.search_player_src(EP, candidates, Event())
    assert candidates == []


def test_blogger_fallback(source, responses):
    media = "https://v.googlevideo.com/videoplayback?itag=22"
    responses.extend(
        [
            (
                ("GET", EP),
                PLAYER.split("<button")[0] + '<button data-player-id="token">YTube</button>',
            ),
            (("POST", BASE + "/php/loader.php"), {"success": True, "url": "abc"}),
            (
                ("GET", "https://www.blogger.com/video.g?token=AD6v5dabc"),
                '{"FdrFJe":"123","cfb2h":"build"}',
            ),
            (
                ("POST", "https://www.blogger.com/_/BloggerVideoPlayerUi/data/batchexecute"),
                [[None, None, json.dumps([None, None, [[media]]])]],
            ),
        ]
    )
    candidates = []
    source.search_player_src(EP, candidates, Event())
    assert candidates == [media]


def test_proxy_only_stream_is_not_direct_media(source, responses):
    responses.extend(
        [
            (
                ("GET", EP),
                PLAYER.split("<button")[0] + '<button data-player-id="url_hd_2">HD 2</button>',
            ),
            (
                ("POST", BASE + "/php/loader.php"),
                {"success": True, "url": "https://cdn-sv01.maximaimg.online/stream/index.m3u8"},
            ),
        ]
    )
    candidates = []
    source.search_player_src(EP, candidates, Event())
    assert candidates == []

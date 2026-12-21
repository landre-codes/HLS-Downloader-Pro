"""Fallback final por navegador (Playwright/Puppeteer + navegador do sistema)."""

from __future__ import annotations

import json
import subprocess
import sys
import types

import pytest

from hlsdl.services import browser


@pytest.fixture(autouse=True)
def _no_dns(monkeypatch):
    """Evita resolução DNS real nos testes de página pública."""
    monkeypatch.setattr(browser, "resolves_to_local", lambda host, port=None: False)


def _route(url: str, resource_type: str = "xhr"):
    class FakeRequest:
        def __init__(self, target: str):
            self.url = target
            self.resource_type = resource_type

    class FakeRoute:
        def __init__(self, target: str):
            self.request = FakeRequest(target)
            self.actions: list[str] = []

        def continue_(self):
            self.actions.append("continue")

        def abort(self):
            self.actions.append("abort")

    return FakeRoute(url)


def test_is_ad_or_tracker_blocks_known_hosts_and_keeps_media():
    assert browser._is_ad_or_tracker("https://doubleclick.net/pagead/js/adsbygoogle.js")
    assert browser._is_ad_or_tracker("https://securepubads.g.doubleclick.net/tag/js/gpt.js")
    assert browser._is_ad_or_tracker("https://www.googletagmanager.com/gtag/js?id=G-1")
    assert browser._is_ad_or_tracker("https://cdn.example/ads/banner.js")
    assert browser._is_ad_or_tracker("https://cdn.example/popunder.js")
    assert browser._is_ad_or_tracker("https://cdn.example/prebid.js")
    # Mídia reconhecida nunca é bloqueada, mesmo com caminho suspeito.
    assert not browser._is_ad_or_tracker("https://cdn.example/ads/video.mp4")
    assert not browser._is_ad_or_tracker("https://cdn.example/ad/master.m3u8")
    assert not browser._is_ad_or_tracker("https://cdn.example/download/file.mkv")
    assert not browser._is_ad_or_tracker("https://cdn.example/app.js")
    assert not browser._is_ad_or_tracker("file:///etc/passwd")


def test_build_media_from_probe_ranks_dedupes_and_filters():
    page = "https://site.example/watch/1"
    probe = {
        "page_url": "https://site.example/watch/1?t=1",
        "title": "  Meu Vídeo  ",
        "thumbnail": "/poster.jpg",
        "dom_urls": [
            "https://cdn.example/movie.mp4",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "blob:https://site.example/123",
            "/media/master.m3u8?token=1",
            "https://cdn.example/movie.mp4",
        ],
        "urls": [
            "https://cdn.example/audio.mp3",
            "https://cdn.example/app.js",
            "http://127.0.0.1/private.mp4",
            "https://cdn.example/movie.mp4",
        ],
    }
    media = browser.build_media_from_probe(probe, page)
    assert media is not None
    assert media.url == "https://site.example/media/master.m3u8?token=1"
    assert media.kind == "hls"
    assert media.title == "Meu Vídeo"
    assert media.thumbnail == "https://site.example/poster.jpg"
    assert media.page_url == "https://site.example/watch/1?t=1"
    assert media.candidates[0] == media.url
    assert media.candidates.count("https://cdn.example/movie.mp4") == 1
    assert "https://cdn.example/audio.mp3" in media.candidates
    assert all("127.0.0.1" not in c for c in media.candidates)
    assert all(
        not c.startswith(("file:", "javascript:", "blob:"))
        for c in media.candidates
    )


def test_build_media_from_probe_rejects_empty_and_respects_local_policy():
    assert browser.build_media_from_probe({}, "https://site.example/p") is None
    assert browser.build_media_from_probe(
        {"urls": ["https://site.example/thumb.jpg"]}, "https://site.example/p"
    ) is None
    # Página local pode apontar para mídia local (mesma regra do scraper).
    media = browser.build_media_from_probe(
        {"dom_urls": ["/clip.mp4"]}, "http://127.0.0.1:8080/page"
    )
    assert media is not None
    assert media.url == "http://127.0.0.1:8080/clip.mp4"
    # Já uma página pública não pode apontar para loopback.
    blocked = browser.build_media_from_probe(
        {"urls": ["http://127.0.0.1:8080/clip.mp4"]}, "https://site.example/page"
    )
    assert blocked is None


def test_build_media_from_probe_accepts_content_type_hints_without_extension():
    probe = {
        "urls": ["https://cdn.example/movie.mp4"],
        "dom_urls": "https://ignorado-string.example/video.mp4",
        "typed": [
            {"url": "https://cdn.example/api/stream", "content_type": "application/vnd.apple.mpegurl; charset=utf-8"},
            {"url": "https://cdn.example/seg.ts", "content_type": "video/mp2t"},
            {"url": "https://cdn.example/page", "content_type": "text/html"},
            "invalido",
        ],
    }
    media = browser.build_media_from_probe(probe, "https://site.example/watch")
    assert media is not None
    assert media.url == "https://cdn.example/api/stream"
    assert media.kind == "hls"
    assert "https://cdn.example/movie.mp4" in media.candidates
    assert "https://cdn.example/page" not in media.candidates


def test_build_media_from_probe_ignores_oversized_urls():
    huge = "https://cdn.example/" + "a" * 5000 + ".m3u8"
    media = browser.build_media_from_probe(
        {"dom_urls": [huge], "urls": [huge, "https://cdn.example/ok.mp4"]},
        "https://site.example/watch",
    )
    assert media is not None
    assert media.candidates == ["https://cdn.example/ok.mp4"]


def test_find_system_browser_uses_first_existing_candidate(monkeypatch, tmp_path):
    missing = tmp_path / "missing"
    existing = tmp_path / "browser"
    existing.write_text("x", encoding="utf-8")
    monkeypatch.setattr(
        browser, "_browser_candidates", lambda: [str(missing), str(existing)]
    )
    assert browser.find_system_browser() == str(existing)
    monkeypatch.setattr(browser, "_browser_candidates", lambda: [str(missing)])
    assert browser.find_system_browser() == ""


def test_detect_backend_prefers_playwright_then_puppeteer(monkeypatch):
    monkeypatch.setattr(browser, "_playwright_available", lambda: True)
    monkeypatch.setattr(browser, "_puppeteer_available", lambda: True)
    assert browser.detect_backend() == "playwright"
    monkeypatch.setattr(browser, "_playwright_available", lambda: False)
    assert browser.detect_backend() == "puppeteer"
    monkeypatch.setattr(browser, "_puppeteer_available", lambda: False)
    assert browser.detect_backend() == ""
    assert browser.browser_fallback_available() is False


def test_network_policy_blocks_local_and_dns_targets_for_public_pages(monkeypatch):
    calls: list[str] = []
    rebind = {"host": ""}

    def fake_resolve(host, port=None):
        calls.append(host)
        return host == rebind["host"]

    monkeypatch.setattr(browser, "resolves_to_local", fake_resolve)
    policy = browser._NetworkPolicy("https://site.example/watch")
    assert policy.allows("https://cdn.example/video.m3u8") is True
    assert policy.allows("https://cdn.example/other.mp4") is True
    assert calls.count("cdn.example") == 1  # cache por host
    assert policy.allows("http://127.0.0.1:8080/admin") is False
    assert policy.allows("http://192.168.0.10/x") is False
    assert policy.allows("file:///etc/passwd") is False
    assert policy.allows("javascript:alert(1)") is False
    rebind["host"] = "rebind.example"
    assert policy.allows("https://rebind.example/v.mp4") is False
    # Página local pode acessar mídia local/LAN.
    local = browser._NetworkPolicy("http://127.0.0.1:8080/page")
    assert local.allows("http://192.168.0.10/live.m3u8") is True
    assert local.allows("file:///etc/passwd") is False


def test_discover_with_browser_degrades_when_unavailable(monkeypatch):
    monkeypatch.setattr(browser, "find_system_browser", lambda: "")
    called: list[int] = []
    monkeypatch.setattr(
        browser, "detect_backend", lambda: called.append(1) or "playwright"
    )
    assert browser.discover_with_browser("https://site.example/v") is None
    assert called == []
    # Esquema perigoso nem chega a procurar navegador.
    assert browser.discover_with_browser("file:///etc/passwd") is None


def test_discover_with_browser_uses_probe_and_bounds_options(monkeypatch):
    monkeypatch.setattr(browser, "find_system_browser", lambda: "/usr/bin/chromium")
    monkeypatch.setattr(browser, "detect_backend", lambda: "playwright")
    monkeypatch.setattr(browser, "_puppeteer_available", lambda: False)
    seen: dict = {}

    def fake_probe(url, browser_path, user_agent, timeout, wait_ms,
                   allow_private=False, block_ads=True, light_mode=False):
        seen.update(
            url=url, browser_path=browser_path, user_agent=user_agent,
            timeout=timeout, wait_ms=wait_ms, allow_private=allow_private,
            block_ads=block_ads, light_mode=light_mode,
        )
        return {
            "page_url": url,
            "title": "Player JS",
            "dom_urls": [],
            "urls": ["https://cdn.example/live.m3u8"],
        }

    monkeypatch.setattr(browser, "_probe_playwright", fake_probe)
    media = browser.discover_with_browser(
        "https://site.example/watch", user_agent="ua", timeout=999, wait_ms=99999,
        block_ads=False, light_mode=True,
    )
    assert media is not None and media.url == "https://cdn.example/live.m3u8"
    assert seen["browser_path"] == "/usr/bin/chromium"
    assert seen["user_agent"] == "ua"
    assert seen["timeout"] == browser._PROBE_TIMEOUT_MAX
    assert seen["wait_ms"] == browser._WAIT_MS_MAX
    assert seen["allow_private"] is False
    assert seen["block_ads"] is False and seen["light_mode"] is True

    monkeypatch.setattr(browser, "_probe_playwright", lambda *a, **k: None)
    assert browser.discover_with_browser("https://site.example/watch") is None

    monkeypatch.setattr(browser, "detect_backend", lambda: "puppeteer")
    calls: list[tuple] = []
    monkeypatch.setattr(
        browser, "_probe_puppeteer", lambda *a, **k: calls.append(a) or None
    )
    assert browser.discover_with_browser("https://site.example/watch") is None
    assert len(calls) == 1


def test_discover_falls_back_to_puppeteer_when_playwright_fails(monkeypatch):
    monkeypatch.setattr(browser, "find_system_browser", lambda: "/usr/bin/brave")
    monkeypatch.setattr(browser, "detect_backend", lambda: "playwright")
    monkeypatch.setattr(browser, "_puppeteer_available", lambda: True)
    monkeypatch.setattr(browser, "_probe_playwright", lambda *a, **k: None)
    calls: list[str] = []

    def fake_puppeteer(url, browser_path, user_agent, timeout, wait_ms,
                       allow_private=False, block_ads=True, light_mode=False):
        calls.append(url)
        return {
            "page_url": url,
            "title": "Via Puppeteer",
            "dom_urls": ["https://cdn.example/video.mp4"],
        }

    monkeypatch.setattr(browser, "_probe_puppeteer", fake_puppeteer)
    media = browser.discover_with_browser("https://site.example/watch")
    assert media is not None and media.url == "https://cdn.example/video.mp4"
    assert calls == ["https://site.example/watch"]


def test_discover_with_browser_blocks_final_local_redirect(monkeypatch):
    monkeypatch.setattr(browser, "find_system_browser", lambda: "/usr/bin/brave")
    monkeypatch.setattr(browser, "detect_backend", lambda: "playwright")
    monkeypatch.setattr(browser, "_puppeteer_available", lambda: False)
    monkeypatch.setattr(
        browser,
        "_probe_playwright",
        lambda *a, **k: {
            "page_url": "http://127.0.0.1:8080/admin",
            "urls": ["http://127.0.0.1:8080/admin/video.mp4"],
            "dom_urls": [],
        },
    )
    assert browser.discover_with_browser("https://site.example/watch") is None


def test_probe_playwright_collects_requests_responses_dom_and_routes(monkeypatch):
    state: dict = {}

    class FakeRequest:
        def __init__(self, url: str):
            self.url = url

    class FakeResponse:
        def __init__(self, url: str, headers: dict):
            self.url = url
            self.headers = headers

    class FakePage:
        url = "https://site.example/final"

        def on(self, event, callback):
            state.setdefault("handlers", {})[event] = callback

        def goto(self, url, **kwargs):
            assert kwargs["wait_until"] == "domcontentloaded"
            state["goto"] = url
            state["handlers"]["request"](FakeRequest("https://cdn.example/live.m3u8"))
            state["handlers"]["response"](
                FakeResponse(
                    "https://cdn.example/api/stream",
                    {"content-type": "application/vnd.apple.mpegurl; charset=utf-8"},
                )
            )

        def wait_for_timeout(self, ms):
            state.setdefault("waits", []).append(ms)
            if len(state["waits"]) == 1:
                state["handlers"]["request"](FakeRequest("https://cdn.example/extra.mp4"))

        def evaluate(self, script):
            assert "querySelectorAll" in script
            if "el.play" in script:
                return None
            return {
                "href": "https://site.example/final",
                "title": "Ao vivo",
                "poster": "/p.jpg",
                "dom": ["/clip.mp4"],
                "resources": ["https://cdn.example/seg.ts"],
            }

    class FakeContext:
        def route(self, pattern, handler):
            state["route_pattern"] = pattern
            state["route"] = handler

        def on(self, event, callback):
            state.setdefault("context_events", {})[event] = callback

        def new_page(self):
            return FakePage()

    class FakeBrowser:
        def new_context(self, **kwargs):
            state["context"] = kwargs
            return FakeContext()

        def close(self):
            state["closed"] = True

    class FakeChromium:
        def launch(self, **kwargs):
            state["launch"] = kwargs
            return FakeBrowser()

    class FakePlaywright:
        chromium = FakeChromium()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    package = types.ModuleType("playwright")
    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = lambda: FakePlaywright()
    package.sync_api = sync_api
    monkeypatch.setitem(sys.modules, "playwright", package)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)

    probe = browser._probe_playwright(
        "https://site.example/watch", "/usr/bin/chromium", "ua", 20.0, 1500
    )
    assert probe is not None
    assert state["goto"] == "https://site.example/watch"
    assert state["waits"] == [1500, 900]
    assert state["launch"]["executable_path"] == "/usr/bin/chromium"
    assert state["launch"]["headless"] is True
    assert "--disable-extensions" in state["launch"]["args"]
    assert state["context"]["user_agent"] == "ua"
    assert state["context"]["service_workers"] == "block"
    assert "page" in state["context_events"]
    assert state["closed"] is True
    assert "https://cdn.example/live.m3u8" in probe["urls"]
    assert "https://cdn.example/seg.ts" in probe["urls"]
    assert probe["dom_urls"] == ["/clip.mp4"]
    assert probe["typed"] == [
        {
            "url": "https://cdn.example/api/stream",
            "content_type": "application/vnd.apple.mpegurl",
        }
    ]
    assert probe["title"] == "Ao vivo"
    assert probe["thumbnail"] == "/p.jpg"
    assert probe["page_url"] == "https://site.example/final"

    # A política de rota bloqueia loopback/esquema inválido e libera CDN.
    assert state["route_pattern"] == "**/*"
    allowed = _route("https://cdn.example/video.mp4")
    state["route"](allowed)
    assert allowed.actions == ["continue"]
    blocked = _route("http://127.0.0.1:8080/admin")
    state["route"](blocked)
    assert blocked.actions == ["abort"]
    script = _route("file:///etc/passwd")
    state["route"](script)
    assert script.actions == ["abort"]
    # Anúncios/rastreadores conhecidos são abortados por padrão.
    ad = _route("https://doubleclick.net/pagead/js/adsbygoogle.js", "script")
    state["route"](ad)
    assert ad.actions == ["abort"]
    ad_path = _route("https://cdn.example/ads/banner.js", "script")
    state["route"](ad_path)
    assert ad_path.actions == ["abort"]
    # Mídia da página nunca é bloqueada pelo filtro de anúncios.
    media = _route("https://cdn.example/ads/video.mp4", "media")
    state["route"](media)
    assert media.actions == ["continue"]


def test_probe_playwright_light_mode_and_ads_toggle(monkeypatch):
    state: dict = {}

    class FakePage:
        url = "https://site.example/final"

        def on(self, event, callback):
            pass

        def goto(self, url, **kwargs):
            pass

        def wait_for_timeout(self, ms):
            pass

        def evaluate(self, script):
            return {"href": "https://site.example/final", "title": "x", "dom": [], "resources": []}

    class FakeContext:
        def route(self, pattern, handler):
            state["route"] = handler

        def on(self, event, callback):
            pass

        def new_page(self):
            return FakePage()

    class FakeBrowser:
        def new_context(self, **kwargs):
            return FakeContext()

        def close(self):
            pass

    class FakeChromium:
        def launch(self, **kwargs):
            return FakeBrowser()

    class FakePlaywright:
        chromium = FakeChromium()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    package = types.ModuleType("playwright")
    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = lambda: FakePlaywright()
    package.sync_api = sync_api
    monkeypatch.setitem(sys.modules, "playwright", package)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)

    probe = browser._probe_playwright(
        "https://site.example/watch", "/usr/bin/chromium", "ua", 10.0, 500,
        block_ads=False, light_mode=True,
    )
    assert probe is not None
    for rtype in ("image", "font", "stylesheet"):
        r = _route("https://cdn.example/poster.jpg", rtype)
        state["route"](r)
        assert r.actions == ["abort"], rtype
    for rtype in ("script", "xhr", "fetch", "media", "document"):
        r = _route("https://cdn.example/app.js", rtype)
        state["route"](r)
        assert r.actions == ["continue"], rtype
    # Com block_ads=False, anúncio conhecido não é bloqueado pelo filtro.
    ad = _route("https://doubleclick.net/pagead/js/adsbygoogle.js", "script")
    state["route"](ad)
    assert ad.actions == ["continue"]


def test_probe_playwright_rejects_final_url_blocked_by_policy(monkeypatch):
    class FakeContext:
        def route(self, pattern, handler):
            pass

        def new_page(self):
            return FakePage()

    class FakePage:
        url = "https://site.example/final"

        def on(self, event, callback):
            pass

        def goto(self, url, **kwargs):
            pass

        def wait_for_timeout(self, ms):
            pass

        def evaluate(self, script):
            return {"href": "http://127.0.0.1:8080/admin", "title": "x", "dom": [], "resources": []}

    class FakeBrowser:
        def new_context(self, **kwargs):
            return FakeContext()

        def close(self):
            pass

    class FakeChromium:
        def launch(self, **kwargs):
            return FakeBrowser()

    class FakePlaywright:
        chromium = FakeChromium()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    package = types.ModuleType("playwright")
    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = lambda: FakePlaywright()
    package.sync_api = sync_api
    monkeypatch.setitem(sys.modules, "playwright", package)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)
    assert browser._probe_playwright(
        "https://site.example/watch", "/usr/bin/chromium", "", 10.0, 500
    ) is None


def test_probe_puppeteer_runs_node_with_system_browser(monkeypatch):
    monkeypatch.setattr(browser, "node_executable", lambda: "/usr/bin/node")
    payload = {
        "href": "https://site.example/final",
        "title": "Player",
        "poster": "/poster.png",
        "dom": ["/clip.mp4"],
        "urls": ["https://cdn.example/video.m3u8"],
        "typed": [
            {"url": "https://cdn.example/api/stream", "content_type": "application/vnd.apple.mpegurl"}
        ],
    }
    captured: dict = {"cmds": [], "kwargs": []}

    class FakeProc:
        returncode = 0

        def __init__(self, cmd, **kwargs):
            captured["cmds"].append(cmd)
            captured["kwargs"].append(kwargs)
            self.pid = 123

        def communicate(self, timeout=None):
            return json.dumps(payload), ""

        def poll(self):
            return 0

    monkeypatch.setattr(browser.subprocess, "Popen", FakeProc)
    probe = browser._probe_puppeteer(
        "https://site.example/watch", "/opt/chrome", "ua", 10.0, 1200
    )
    assert probe is not None
    cmd = captured["cmds"][0]
    assert cmd[0] == "/usr/bin/node"
    assert cmd[2] == browser._PUPPETEER_PROBE_JS
    assert cmd[3:6] == ["https://site.example/watch", "/opt/chrome", "1200"]
    assert cmd[6] == "10000"
    assert cmd[7] == "ua"
    assert cmd[8:10] == ["1", "0"]
    assert "NODE_PATH" in captured["kwargs"][0]["env"]
    assert probe["urls"] == ["https://cdn.example/video.m3u8"]
    assert probe["dom_urls"] == ["/clip.mp4"]
    assert probe["typed"] == [
        {"url": "https://cdn.example/api/stream", "content_type": "hls"}
    ]
    assert probe["page_url"] == "https://site.example/final"
    assert probe["thumbnail"] == "/poster.png"
    # Flags de bloqueio são repassadas ao script Node (e o hostlist embutido).
    browser._probe_puppeteer(
        "https://site.example/watch", "/opt/chrome", "ua", 10.0, 1200,
        block_ads=False, light_mode=True,
    )
    cmd2 = captured["cmds"][1]
    assert cmd2[8:10] == ["0", "1"]
    assert "doubleclick.net" in cmd2[2] and "isAdUrl" in cmd2[2]


def test_probe_puppeteer_handles_timeout_and_bad_output(monkeypatch):
    monkeypatch.setattr(browser, "node_executable", lambda: "/usr/bin/node")
    terminated: list[int] = []
    monkeypatch.setattr(browser, "terminate_tree", lambda proc: terminated.append(proc.pid))

    class TimeoutProc:
        returncode = None
        pid = 77

        def __init__(self, cmd, **kwargs):
            self.calls = 0

        def communicate(self, timeout=None):
            self.calls += 1
            if self.calls == 1:
                raise subprocess.TimeoutExpired(cmd="node", timeout=timeout)
            return "", ""

        def poll(self):
            return None if self.calls == 1 else 0

    monkeypatch.setattr(browser.subprocess, "Popen", TimeoutProc)
    assert browser._probe_puppeteer("https://site.example/v", "/opt/chrome", "", 5.0, 500) is None
    assert terminated == [77]

    class BadJsonProc:
        returncode = 0
        pid = 78

        def __init__(self, cmd, **kwargs):
            pass

        def communicate(self, timeout=None):
            return "not-json", ""

        def poll(self):
            return 0

    monkeypatch.setattr(browser.subprocess, "Popen", BadJsonProc)
    assert browser._probe_puppeteer("https://site.example/v", "/opt/chrome", "", 5.0, 500) is None

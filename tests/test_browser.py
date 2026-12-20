"""Fallback final por navegador (Playwright/Puppeteer + navegador do sistema)."""

from __future__ import annotations

import json
import subprocess
import sys
import types

from hlsdl.services import browser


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
    seen: dict = {}

    def fake_probe(url, browser_path, user_agent, timeout, wait_ms):
        seen.update(
            url=url, browser_path=browser_path, user_agent=user_agent,
            timeout=timeout, wait_ms=wait_ms,
        )
        return {
            "page_url": url,
            "title": "Player JS",
            "dom_urls": [],
            "urls": ["https://cdn.example/live.m3u8"],
        }

    monkeypatch.setattr(browser, "_probe_playwright", fake_probe)
    media = browser.discover_with_browser(
        "https://site.example/watch", user_agent="ua", timeout=999, wait_ms=99999
    )
    assert media is not None and media.url == "https://cdn.example/live.m3u8"
    assert seen["browser_path"] == "/usr/bin/chromium"
    assert seen["user_agent"] == "ua"
    assert seen["timeout"] == browser._PROBE_TIMEOUT_MAX
    assert seen["wait_ms"] == browser._WAIT_MS_MAX

    monkeypatch.setattr(browser, "_probe_playwright", lambda *a: None)
    assert browser.discover_with_browser("https://site.example/watch") is None

    monkeypatch.setattr(browser, "detect_backend", lambda: "puppeteer")
    calls: list[tuple] = []
    monkeypatch.setattr(
        browser, "_probe_puppeteer", lambda *a: calls.append(a) or None
    )
    assert browser.discover_with_browser("https://site.example/watch") is None
    assert len(calls) == 1


def test_probe_playwright_collects_requests_and_dom(monkeypatch):
    state: dict = {}

    class FakeRequest:
        def __init__(self, url: str):
            self.url = url

    class FakePage:
        url = "https://site.example/final"

        def on(self, event, callback):
            state.setdefault("handlers", {})[event] = callback

        def goto(self, url, **kwargs):
            assert kwargs["wait_until"] == "domcontentloaded"
            state["goto"] = url
            state["handlers"]["request"](FakeRequest("https://cdn.example/live.m3u8"))

        def wait_for_timeout(self, ms):
            assert ms == 1500
            state["handlers"]["request"](FakeRequest("https://cdn.example/extra.mp4"))

        def evaluate(self, script):
            assert "querySelectorAll" in script
            return {
                "href": "https://site.example/final",
                "title": "Ao vivo",
                "poster": "/p.jpg",
                "dom": ["/clip.mp4"],
                "resources": ["https://cdn.example/seg.ts"],
            }

    class FakeContext:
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
    assert state["launch"]["executable_path"] == "/usr/bin/chromium"
    assert state["launch"]["headless"] is True
    assert state["context"]["user_agent"] == "ua"
    assert state["closed"] is True
    assert "https://cdn.example/live.m3u8" in probe["urls"]
    assert "https://cdn.example/seg.ts" in probe["urls"]
    assert probe["dom_urls"] == ["/clip.mp4"]
    assert probe["title"] == "Ao vivo"
    assert probe["thumbnail"] == "/p.jpg"
    assert probe["page_url"] == "https://site.example/final"


def test_probe_puppeteer_runs_node_with_system_browser(monkeypatch):
    monkeypatch.setattr(browser, "_node_path", lambda: "/usr/bin/node")
    payload = {
        "href": "https://site.example/final",
        "title": "Player",
        "poster": "/poster.png",
        "dom": ["/clip.mp4"],
        "urls": ["https://cdn.example/video.m3u8"],
    }
    captured: dict = {}

    class FakeProc:
        returncode = 0

        def __init__(self, cmd, **kwargs):
            captured["cmd"] = cmd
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
    cmd = captured["cmd"]
    assert cmd[0] == "/usr/bin/node"
    assert cmd[2] == browser._PUPPETEER_PROBE_JS
    assert cmd[3:6] == ["https://site.example/watch", "/opt/chrome", "1200"]
    assert cmd[6] == "10000"
    assert cmd[7] == "ua"
    assert probe["urls"] == ["https://cdn.example/video.m3u8"]
    assert probe["dom_urls"] == ["/clip.mp4"]
    assert probe["page_url"] == "https://site.example/final"
    assert probe["thumbnail"] == "/poster.png"


def test_probe_puppeteer_handles_timeout_and_bad_output(monkeypatch):
    monkeypatch.setattr(browser, "_node_path", lambda: "/usr/bin/node")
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

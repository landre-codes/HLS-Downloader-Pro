"""Testes do extrator de mídia embutida em HTML (``services/scraper.py``).

Cobrem os formatos que ferramentas como o 9XBuddy reconhecem: metadados
Open Graph/Twitter, JSON-LD, tags ``<video>/<source>``, atributos ``data-*``,
JSON de player com escapes, base64, caminhos relativos e iframes de player.
"""

from __future__ import annotations

import base64
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from hlsdl.services.scraper import (
    HtmlMediaScraper,
    classify_media_url,
)


class _Server:
    def __init__(self, routes):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                path = urlsplit(self.path).path
                route = outer.routes.get(path)
                if route is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                status, ctype, body = route
                if isinstance(body, str):
                    body = body.encode("utf-8")
                self.send_response(status)
                if ctype:
                    self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.routes = routes
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _html(body: str):
    return (200, "text/html; charset=utf-8", body)


def _discover(base: str, path: str = "/page", **kwargs):
    scraper = HtmlMediaScraper("test-agent", timeout=5, **kwargs)
    return scraper.discover(base + path)


def test_classify_media_url_variants():
    assert classify_media_url("https://cdn.example/master.m3u8?token=1")[0] == "hls"
    assert classify_media_url("https://cdn.example/manifest.mpd")[0] == "dash"
    assert classify_media_url("https://cdn.example/play?format=m3u8")[0] == "hls"
    assert classify_media_url("https://cdn.example/v.mp4")[0] == "video"
    assert classify_media_url("https://cdn.example/v.webm")[0] == "video"
    assert classify_media_url("https://cdn.example/v.mkv")[0] == "video"
    assert classify_media_url("https://cdn.example/v.flv")[0] == "video"
    assert classify_media_url("https://cdn.example/a.mp3")[0] == "audio"
    assert classify_media_url("https://cdn.example/a.m4a")[0] == "audio"
    assert classify_media_url("https://cdn.example/play?mime=video/mp4")[0] == "video"
    assert classify_media_url("https://cdn.example/play?mime=audio/mpeg")[0] == "audio"
    assert classify_media_url("https://cdn.example/thumb.jpg") is None
    assert classify_media_url("https://cdn.example/app.js") is None
    assert classify_media_url("https://cdn.example/page") is None


def test_json_ld_video_object_with_thumbnail_and_title():
    body = """
    <html><head><title>Fallback title</title>
    <script type="application/ld+json">
    {"@type": "VideoObject", "name": "Filme de Teste",
     "contentUrl": "https://cdn.example/movie.mp4",
     "thumbnailUrl": "https://cdn.example/thumb.jpg"}
    </script></head><body></body></html>
    """
    with _Server({"/page": _html(body)}) as server:
        media = _discover(server.base)
        assert media is not None
        assert media.url == "https://cdn.example/movie.mp4"
        assert media.kind == "video"
        assert media.title == "Filme de Teste"
        assert media.thumbnail == "https://cdn.example/thumb.jpg"


def test_open_graph_and_twitter_meta_tags():
    body = """
    <html><head>
      <meta property="og:title" content="Título OG">
      <meta property="og:image" content="/img/poster.png">
      <meta property="og:video" content="https://cdn.example/stream.m3u8">
      <meta name="twitter:player:stream" content="https://cdn.example/alt.mp4">
    </head><body></body></html>
    """
    with _Server({"/page": _html(body)}) as server:
        media = _discover(server.base)
        assert media is not None
        # HLS tem prioridade sobre MP4 direto.
        assert media.url == "https://cdn.example/stream.m3u8"
        assert media.kind == "hls"
        assert media.title == "Título OG"
        assert media.thumbnail == server.base + "/img/poster.png"
        assert "https://cdn.example/alt.mp4" in media.candidates
        assert media.candidates[0] == media.url


def test_video_source_relative_and_base_href():
    body = """
    <html><head><base href="/media/"></head>
    <body><video poster="poster.jpg"><source src="clip.webm" type="video/webm"></video></body>
    </html>
    """
    with _Server({"/page": _html(body)}) as server:
        media = _discover(server.base)
        assert media is not None
        assert media.url == server.base + "/media/clip.webm"
        assert media.kind == "video"
        assert media.thumbnail == server.base + "/media/poster.jpg"


def test_protocol_relative_and_data_attributes():
    body = """
    <html><body>
      <div data-video-url="//cdn.example/embed/player.mp4" data-hls="/hls/live.m3u8"></div>
      <a href="/downloads/audio.mp3">audio</a>
    </body></html>
    """
    with _Server({"/page": _html(body)}) as server:
        media = _discover(server.base)
        assert media is not None
        assert media.url == server.base + "/hls/live.m3u8"
        assert media.kind == "hls"
        # Protocol-relative herda o esquema da página (http no servidor local).
        assert any(c.endswith("//cdn.example/embed/player.mp4") for c in media.candidates)
        assert server.base + "/downloads/audio.mp3" in media.candidates


def test_escaped_json_in_inline_script():
    body = r"""
    <html><body><script>
      window.__PLAYER__ = {"sources":[
        {"file":"https:\/\/cdn.example\/video.mp4?token=abc\u0026exp=9"},
        {"file":"\/media\/master.m3u8?x=1"}
      ]};
    </script></body></html>
    """
    with _Server({"/page": _html(body)}) as server:
        media = _discover(server.base)
        assert media is not None
        assert media.url == server.base + "/media/master.m3u8?x=1"
        assert "https://cdn.example/video.mp4?token=abc&exp=9" in media.candidates


def test_base64_embedded_url_is_decoded():
    encoded = base64.b64encode(b"https://cdn.example/from-base64.mp4").decode("ascii")
    body = f'<html><body><script>var cfg = {{src: "{encoded}"}};</script></body></html>'
    with _Server({"/page": _html(body)}) as server:
        media = _discover(server.base)
        assert media is not None
        assert media.url == "https://cdn.example/from-base64.mp4"


def test_percent_encoded_url_in_attribute():
    body = (
        '<html><body><a href="https%3A%2F%2Fcdn.example%2Fenc.mp4">x</a>'
        "</body></html>"
    )
    with _Server({"/page": _html(body)}) as server:
        media = _discover(server.base)
        assert media is not None
        assert media.url == "https://cdn.example/enc.mp4"


def test_iframe_player_is_followed_with_depth_limit():
    player = """
    <html><body><script>
      var player = {hls: "https://cdn.example/from-iframe.m3u8"};
    </script></body></html>
    """
    page = '<html><body><iframe src="/player.html"></iframe></body></html>'
    with _Server({"/page": _html(page), "/player.html": _html(player)}) as server:
        media = _discover(server.base)
        assert media is not None
        assert media.url == "https://cdn.example/from-iframe.m3u8"
        # Com profundidade 0 o iframe não é seguido.
        shallow = _discover(server.base, max_depth=0)
        assert shallow is None


def test_og_video_iframe_embed_is_followed():
    player = '<html><body><video src="https://cdn.example/og-iframe.mp4"></video></body></html>'
    page = (
        '<html><head><meta property="og:video:iframe" content="/embed/123">'
        "</head><body></body></html>"
    )
    with _Server({"/page": _html(page), "/embed/123": _html(player)}) as server:
        media = _discover(server.base)
        assert media is not None
        assert media.url == "https://cdn.example/og-iframe.mp4"


def test_max_pages_bounds_iframe_crawl():
    page = (
        '<html><body><iframe src="/a"></iframe><iframe src="/b"></iframe></body></html>'
    )
    other = '<html><body><video src="https://cdn.example/from-b.mp4"></video></body></html>'
    with _Server({"/page": _html(page), "/a": _html("<html></html>"), "/b": _html(other)}) as server:
        # Com apenas 2 páginas (page + 1 iframe), o segundo iframe não é lido.
        media = _discover(server.base, max_pages=2)
        assert media is None
        media2 = _discover(server.base, max_pages=3)
        assert media2 is not None
        assert media2.url == "https://cdn.example/from-b.mp4"


def test_ranking_prefers_hls_and_candidates_are_deduplicated():
    body = """
    <html><body>
      <video src="https://cdn.example/movie.mp4"></video>
      <video src="https://cdn.example/movie.mp4"></video>
      <source src="https://cdn.example/master.m3u8">
    </body></html>
    """
    with _Server({"/page": _html(body)}) as server:
        media = _discover(server.base)
        assert media is not None
        assert media.url == "https://cdn.example/master.m3u8"
        assert media.kind == "hls"
        assert media.candidates.count("https://cdn.example/movie.mp4") == 1
        assert len(media.candidates) == 2


def test_non_media_and_local_candidates_from_public_page_are_rejected():
    # Página local pode apontar para candidatos locais (testes), mas nunca
    # para esquemas perigosos.
    body = """
    <html><body>
      <img src="/poster.jpg"><script src="/app.js"></script>
      <video src="file:///etc/passwd"></video>
      <video src="javascript:alert(1)"></video>
      <video src="data:video/mp4;base64,AAAA"></video>
    </body></html>
    """
    with _Server({"/page": _html(body)}) as server:
        assert _discover(server.base) is None


def test_non_html_response_and_error_status_return_none():
    with _Server({
        "/binary": (200, "application/octet-stream", b"\x00\x01\x02"),
        "/missing": (404, "text/html", "<html><video src='/x.mp4'></video></html>"),
        "/json": (200, "application/json", '{"contentUrl": "https://cdn.example/a.mp4"}'),
    }) as server:
        assert _discover(server.base, "/binary") is None
        assert _discover(server.base, "/missing") is None
        # JSON de player (Content-Type application/json) também é aceito.
        media = _discover(server.base, "/json")
        assert media is not None and media.url == "https://cdn.example/a.mp4"


def test_json_ld_nested_and_image_object_thumbnail():
    body = """
    <html><head><script type="application/ld+json">
    {"@graph": [
      {"@type": "BreadcrumbList"},
      {"@type": "VideoObject", "name": "Nested",
       "contentUrl": "https://cdn.example/nested.mp4",
       "thumbnailUrl": {"@type": "ImageObject", "url": "https://cdn.example/t.png"}}
    ]}
    </script></head><body></body></html>
    """
    with _Server({"/page": _html(body)}) as server:
        media = _discover(server.base)
        assert media is not None
        assert media.url == "https://cdn.example/nested.mp4"
        assert media.title == "Nested"
        assert media.thumbnail == "https://cdn.example/t.png"

"""Raspagem de páginas HTML em busca de manifestos HLS/DASH ou mídia direta.

Dependência opcional: ``requests`` + ``beautifulsoup4``. Se ausentes, o
fallback fica desabilitado (``HAS_SCRAPER = False``) e o app segue funcional.

A política de rede é aplicada manualmente:

* somente HTTP/HTTPS;
* redirecionamentos são seguidos um a um (máximo configurável), revalidando
  esquema, destino local/privado e cabeçalhos a cada salto;
* ``Referer`` só é enviado entre origens iguais e nunca contém query,
  fragmento ou credenciais;
* o corpo é lido em streaming com limite de bytes descompactados;
* páginas públicas não podem apontar candidatos/iframes para hosts locais.

Além de ``<video>``/``<source>`` e JSON-LD, o extrator cobre metadados
Open Graph/Twitter, atributos ``data-*``, JSON de players (incluindo URLs
escapadas), base64, caminhos relativos/protocol-relative e iframes de player
com recursão limitada.
"""

from __future__ import annotations

import base64
import binascii
import html as html_lib
import json
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import unquote, urljoin, urlsplit

from ..netpolicy import (
    UrlPolicyError,
    is_local_url,
    redirect_allowed,
    referer_for,
    validate_http_url,
)

log = logging.getLogger("hlsdl")

try:
    import requests
    from bs4 import BeautifulSoup

    HAS_SCRAPER = True
except ImportError:  # pragma: no cover - ambiente sem as libs opcionais
    HAS_SCRAPER = False

M3U8_RE = re.compile(r"https?://[^\"'\s<>\\]+\.m3u8[^\"'\s<>\\]*", re.IGNORECASE)
DIRECT_MEDIA_RE = re.compile(
    r"https?://[^\"'\s<>\\]+\.(?:mp4|webm|mkv|mov|avi|mp3|m4a)[^\"'\s<>\\]*",
    re.IGNORECASE,
)

# URLs absolutas (http/https) ou protocol-relative (//cdn...). A barra
# invertida é removida antes pelo normalizador de escapes de JSON.
_ABS_URL_RE = re.compile(r"(?:https?:)?//[^\s\"'<>`\\]+", re.IGNORECASE)
# Esquemas que nunca devem ser raspados como URL (inclui file:///... que,
# sem isto, teria o trecho "//..." capturado como protocol-relative).
_NON_HTTP_URL_RE = re.compile(
    r"(?i)\b(?:file|javascript|data|blob|about|vbscript):[^\s\"'<>`]*"
)
# Caminhos relativos entre aspas que terminam em extensão de mídia.
_QUOTED_MEDIA_RE = re.compile(
    r"""["'](?P<url>[^"'\s<>\\]{1,2048}?\.(?:m3u8|mpd|mp4|webm|mkv|mov|m4v|avi|flv|"""
    r"""ts|3gp|ogv|mpg|mpeg|wmv|mp3|m4a|aac|ogg|oga|opus|wav|flac|wma)"""
    r"""(?:\?[^"'\s<>]*)?)["']""",
    re.IGNORECASE,
)
_UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})")
_BASE64_RE = re.compile(r"(?<![A-Za-z0-9+/_=-])([A-Za-z0-9+/_-]{24,4096}={0,2})(?![A-Za-z0-9+/_=-])")
_EMBED_EXT_RE = re.compile(r"\.(?:php|html?|aspx?|jsp)(?:$|[?#])", re.IGNORECASE)

TRAILING = ".,;:!?)]}>\"'"

VIDEO_EXT = (
    ".mp4", ".webm", ".mkv", ".mov", ".m4v", ".avi", ".flv", ".ts",
    ".3gp", ".ogv", ".mpg", ".mpeg", ".wmv",
)
AUDIO_EXT = (
    ".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".wav", ".flac", ".wma",
)
_MEDIA_EXT = VIDEO_EXT + AUDIO_EXT + (".m3u8", ".mpd")

_HTML_TYPES = (
    "text/html",
    "application/xhtml+xml",
    "application/xml",
    "text/xml",
    "text/plain",
)
_REDIRECT_CODES = {301, 302, 303, 307, 308}
_DEFAULT_MAX_BYTES = 4 * 1024 * 1024
_DEFAULT_MAX_REDIRECTS = 5
_DEFAULT_MAX_PAGES = 4
_DEFAULT_MAX_DEPTH = 2
_READ_CHUNK = 64 * 1024

# Ordem de preferência dos tipos de mídia (menor = melhor).
_KIND_RANK = {"hls": 0, "dash": 1, "video": 2, "audio": 3}

# Fontes (menor = mais confiável).
_SRC_TAG = 0       # <video>/<source>/<audio>/<meta>/JSON-LD
_SRC_DATA = 1      # atributos data-* e <a href> direto
_SRC_SCRIPT = 2    # regex em scripts/HTML bruto
_SRC_EMBED = 3     # página de iframe/embed

_META_MEDIA_KEYS = {
    "og:video",
    "og:video:url",
    "og:video:secure_url",
    "og:video:iframe",
    "og:audio",
    "og:audio:url",
    "og:audio:secure_url",
    "twitter:player:stream",
    "contenturl",
}
_VIDEO_ATTRS = (
    "src", "data-src", "data-url", "data-video", "data-video-url",
    "data-file", "data-stream", "data-hls", "data-mp4", "data-source",
    "data-content", "data-playlist", "data-src-hls", "data-dash",
)


class _ResponseTooLarge(RuntimeError):
    pass


@dataclass
class ScrapedMedia:
    """Resultado da descoberta de mídia em uma página."""

    url: str
    kind: str = ""
    title: str = ""
    thumbnail: str = ""
    candidates: list[str] = field(default_factory=list)
    page_url: str = ""


@dataclass
class _Candidate:
    url: str
    kind: str
    source_rank: int
    subtype_rank: int
    depth: int
    order: int


def _content_type_is_html(value: str) -> bool:
    ctype = (value or "").split(";", 1)[0].strip().lower()
    if not ctype:
        return True  # alguns servidores legados omitem Content-Type
    if ctype in _HTML_TYPES:
        return True
    # JSON-LD e páginas de player às vezes vêm como application/json.
    return ctype.endswith("+xml") or ctype == "application/json"


def _read_limited(response, max_bytes: int) -> bytes:
    """Lê o corpo descompactado sem exceder ``max_bytes``."""
    declared = response.headers.get("Content-Length")
    try:
        if declared and int(declared) > max_bytes:
            raise _ResponseTooLarge("declared_content_length")
    except (TypeError, ValueError):
        pass
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_content(_READ_CHUNK):
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise _ResponseTooLarge("response_too_large")
        chunks.append(chunk)
    return b"".join(chunks)


def _decode_body(body: bytes, response) -> str:
    # Não usar ``apparent_encoding``: em respostas em streaming ele tenta
    # carregar o corpo novamente e ignora o limite de bytes.
    encoding = getattr(response, "encoding", None) or "utf-8"
    try:
        return body.decode(encoding, errors="replace")
    except (LookupError, TypeError):
        return body.decode("utf-8", errors="replace")


def _decode_js_escapes(text: str) -> str:
    """Desfaz escapes comuns de JSON/JS/HTML em URLs embutidas."""
    if not text:
        return ""
    if "\\/" in text:
        text = text.replace("\\/", "/")
    if "\\u" in text:
        text = _UNICODE_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 16)), text)
    if "&" in text:
        text = html_lib.unescape(text)
    return text


def _maybe_unquote(value: str) -> str:
    """Decodifica URLs inteiras codificadas (``https%3A%2F%2F...``)."""
    if not value or "://" in value:
        return value
    lowered = value.lower()
    if "%3a%2f%2f" in lowered or lowered.startswith("%2f%2f"):
        try:
            decoded = unquote(value)
        except Exception:
            return value
        if decoded.lower().startswith(("http://", "https://", "//")):
            return decoded
    return value


def _base64_urls(value: str) -> list[str]:
    """Extrai URLs de mídia codificadas em base64 (limitado)."""
    found: list[str] = []
    if not value or len(value) < 24:
        return found
    for index, match in enumerate(_BASE64_RE.finditer(value)):
        if index >= 400:
            break
        token = match.group(1)
        padded = token + "=" * (-len(token) % 4)
        try:
            if "-" in token or "_" in token:
                raw = base64.urlsafe_b64decode(padded.encode("ascii"))
            else:
                raw = base64.b64decode(padded.encode("ascii"), validate=False)
            decoded = raw.decode("utf-8", errors="ignore")
        except (binascii.Error, ValueError, UnicodeEncodeError):
            continue
        decoded = _decode_js_escapes(decoded).strip()
        if not decoded:
            continue
        if decoded.lower().startswith(("http://", "https://", "//")):
            found.append(decoded)
    return found


def classify_media_url(url: str) -> tuple[str, int] | None:
    """Classifica a URL em ``(tipo, prioridade_do_subtipo)`` ou ``None``.

    Só considera URLs com extensão de mídia conhecida ou dicas fortes na
    query string; imagens, scripts e folhas de estilo são ignorados.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    path = unquote(parts.path or "").lower()
    query = unquote(parts.query or "").lower()
    full = f"{path}?{query}"

    if ".m3u8" in full or "mpegurl" in query or "application/vnd.apple" in query:
        return "hls", 0
    if path.endswith(".mpd") or ".mpd" in path or "dash+xml" in query:
        return "dash", 1

    # Dicas em query string (ex.: /play?format=mp4 ou ?type=video/mp4).
    if any(hint in query for hint in ("m3u8", "mpegurl")):
        return "hls", 0
    if re.search(r"(?:format|type|mime|ext|output)=(?:video|audio)/", query):
        if "audio/" in query and "video/" not in query:
            return "audio", 1
        return "video", 1

    for ext in VIDEO_EXT:
        if path.endswith(ext):
            # MP4/WebM/MKV/MOV são os formatos diretos mais comuns.
            subtype = 0 if ext in (".mp4", ".webm", ".mkv", ".mov", ".m4v") else 1
            return "video", subtype
    for ext in AUDIO_EXT:
        if path.endswith(ext):
            subtype = 0 if ext in (".mp3", ".m4a", ".aac", ".opus", ".flac") else 1
            return "audio", subtype
    return None


class HtmlMediaScraper:
    """Encontra o melhor stream embutido no HTML de uma página."""

    def __init__(
        self,
        user_agent: str,
        timeout: int = 25,
        *,
        max_bytes: int = _DEFAULT_MAX_BYTES,
        max_redirects: int = _DEFAULT_MAX_REDIRECTS,
        session=None,
        allow_private_redirects: bool = False,
        max_pages: int = _DEFAULT_MAX_PAGES,
        max_depth: int = _DEFAULT_MAX_DEPTH,
    ):
        self.user_agent = user_agent
        self.timeout = timeout
        self.max_bytes = max(1, int(max_bytes))
        self.max_redirects = max(0, int(max_redirects))
        self.allow_private_redirects = bool(allow_private_redirects)
        self.max_pages = max(1, int(max_pages))
        self.max_depth = max(0, int(max_depth))
        self._session = session

    def _headers(self, referer: str = "") -> dict:
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
            "image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
        }
        if referer:
            headers["Referer"] = referer
        return headers

    def _fetch_page(
        self,
        url: str,
        *,
        session=None,
        initial_referer: str = "",
    ) -> tuple[str, str] | None:
        """Baixa a página seguindo redirects manualmente.

        Retorna ``(url_final, html)`` ou ``None``.
        """
        try:
            validate_http_url(url)
        except UrlPolicyError as exc:
            log.info("scraper: URL rejeitada (%s)", exc.reason)
            return None

        own_session = False
        if session is None:
            session = self._session
        if session is None:
            session = requests.Session()
            own_session = True
        current = url
        referer = initial_referer if referer_for(url, initial_referer) else ""
        try:
            for hop in range(self.max_redirects + 1):
                try:
                    validate_http_url(current)
                except UrlPolicyError as exc:
                    log.info("scraper: destino rejeitado (%s)", exc.reason)
                    return None
                try:
                    response = session.get(
                        current,
                        headers=self._headers(referer),
                        timeout=(10, self.timeout),
                        allow_redirects=False,
                        stream=True,
                    )
                except Exception as exc:  # rede/HTTP — sem candidato
                    log.info(
                        "scraper: GET falhou (%s)",
                        type(exc).__name__,
                    )
                    return None

                try:
                    if response.status_code in _REDIRECT_CODES:
                        location = response.headers.get("Location") or ""
                        if not location:
                            log.info("scraper: redirect sem Location")
                            return None
                        if hop >= self.max_redirects:
                            log.info("scraper: limite de redirecionamentos excedido")
                            return None
                        target = urljoin(current, location.strip())
                        allowed, reason = redirect_allowed(
                            url,
                            target,
                            allow_private=self.allow_private_redirects,
                        )
                        if not allowed:
                            log.warning("scraper: redirect bloqueado (%s)", reason)
                            return None
                        # O Referer do próximo salto é recalculado a partir do
                        # salto atual; entre origens diferentes ele é omitido.
                        referer = referer_for(target, current)
                        current = target
                        continue
                    response.raise_for_status()
                    content_type = response.headers.get("Content-Type", "")
                    if not _content_type_is_html(content_type):
                        log.info("scraper: Content-Type não-HTML ignorado")
                        return None
                    body = _read_limited(response, self.max_bytes)
                    return current, _decode_body(body, response)
                except _ResponseTooLarge:
                    log.warning(
                        "scraper: resposta excedeu o limite de %d bytes",
                        self.max_bytes,
                    )
                    return None
                except Exception as exc:
                    log.info("scraper: falha ao ler página (%s)", type(exc).__name__)
                    return None
                finally:
                    try:
                        response.close()
                    except Exception:
                        pass
            log.info("scraper: limite de redirecionamentos excedido")
            return None
        finally:
            if own_session:
                try:
                    session.close()
                except Exception:
                    pass

    @staticmethod
    def _candidate_url(value: str, base_url: str) -> str:
        value = _maybe_unquote((value or "").strip())
        if not value:
            return ""
        if value.lower().startswith(("data:", "blob:", "javascript:", "file:", "about:")):
            return ""
        try:
            absolute = urljoin(base_url, value)
            validate_http_url(absolute)
        except (UrlPolicyError, ValueError):
            return ""
        # Remove pontuação final que costuma sobrar de regex/atributos.
        absolute = absolute.rstrip(TRAILING)
        try:
            validate_http_url(absolute)
        except UrlPolicyError:
            return ""
        return absolute

    def _accept_candidate(self, value: str, base_url: str, page_url: str) -> str:
        """Normaliza e aplica a política de origem antes de aceitar."""
        absolute = self._candidate_url(value, base_url)
        if not absolute:
            return ""
        # Uma página pública não pode apontar para 127.0.0.1/LAN (SSRF via
        # conteúdo raspado). Páginas locais continuam podendo.
        if not self.allow_private_redirects and is_local_url(absolute) and not is_local_url(page_url):
            log.warning("scraper: candidato local bloqueado a partir de página pública")
            return ""
        return absolute

    def _collect_from_soup(
        self,
        soup,
        final_url: str,
        base_url: str,
        depth: int,
        out: dict[str, _Candidate],
        state: dict,
        embeds: list[str],
        counter: list[int],
    ) -> None:
        def add(value: str, source_rank: int) -> None:
            if not isinstance(value, str):
                return
            absolute = self._accept_candidate(value, base_url, final_url)
            if not absolute:
                return
            info = classify_media_url(absolute)
            if info is None:
                return
            kind, subtype = info
            counter[0] += 1
            existing = out.get(absolute)
            if existing is None or _KIND_RANK.get(kind, 9) < _KIND_RANK.get(
                existing.kind, 9
            ):
                out[absolute] = _Candidate(
                    url=absolute,
                    kind=kind,
                    source_rank=source_rank,
                    subtype_rank=subtype,
                    depth=depth,
                    order=counter[0],
                )
            elif existing.source_rank > source_rank and _KIND_RANK.get(existing.kind) == _KIND_RANK.get(kind):
                existing.source_rank = source_rank

        def add_raw_text(text: str, source_rank: int) -> None:
            normalized = _decode_js_escapes(text)
            normalized = _NON_HTTP_URL_RE.sub(" ", normalized)
            for match in _ABS_URL_RE.findall(normalized):
                add(match, source_rank)
            for match in _QUOTED_MEDIA_RE.finditer(normalized):
                add(match.group("url"), source_rank)
            if "base64" in normalized.lower() or len(normalized) > 80:
                for value in _base64_urls(normalized):
                    add(value, source_rank)

        # ---------------------------------------------------------- título/meta
        thumbnail = ""
        meta_title = soup.find("meta", attrs={"property": "og:title"}) or soup.find(
            "meta", attrs={"name": "twitter:title"}
        )
        if meta_title and meta_title.get("content"):
            title = str(meta_title.get("content")).strip()
            if title and not state.get("title"):
                state["title"] = title
        # <title> é o fallback mais fraco: JSON-LD/og:title têm prioridade.
        html_title = ""
        if soup.title and soup.title.string:
            html_title = str(soup.title.string).strip()
        if not html_title and soup.find("meta", attrs={"name": "title"}):
            html_title = str(
                soup.find("meta", attrs={"name": "title"}).get("content") or ""
            ).strip()

        for attrs in (
            {"property": "og:image"},
            {"name": "og:image"},
            {"name": "twitter:image"},
            {"property": "twitter:image"},
        ):
            tag = soup.find("meta", attrs=attrs)
            if tag and tag.get("content"):
                thumb = self._accept_candidate(str(tag.get("content")), base_url, final_url)
                if thumb:
                    thumbnail = thumb
                    break
        if thumbnail and not state.get("thumbnail"):
            state["thumbnail"] = thumbnail

        # --------------------------------------------------------------- meta
        for tag in soup.find_all("meta"):
            key = (
                tag.get("property")
                or tag.get("name")
                or tag.get("itemprop")
                or ""
            ).strip().lower()
            content = tag.get("content")
            if not content:
                continue
            if key in _META_MEDIA_KEYS:
                if key == "og:video:iframe" or classify_media_url(str(content)) is None:
                    # og:video/og:video:iframe podem apontar para uma página
                    # de player (embed); o stream real fica dentro dela.
                    embed = self._accept_candidate(str(content), base_url, final_url)
                    if embed:
                        embeds.append(embed)
                else:
                    add(str(content), _SRC_TAG)
            elif key == "twitter:player":
                # Página de player (iframe) — tratada como embed.
                embed = self._accept_candidate(str(content), base_url, final_url)
                if embed:
                    embeds.append(embed)

        # ------------------------------------------------------ tags de mídia
        for tag in soup.find_all(["video", "source", "audio"]):
            for attr in _VIDEO_ATTRS:
                val = tag.get(attr)
                if isinstance(val, str) and val.strip():
                    add(val, _SRC_TAG)
            # <video poster> ajuda na miniatura quando não há og:image.
            poster = tag.get("poster")
            if poster and not state.get("thumbnail"):
                thumb = self._accept_candidate(str(poster), base_url, final_url)
                if thumb:
                    state["thumbnail"] = thumb

        # -------------------------------------------------- iframes e embeds
        for tag in soup.find_all(["iframe", "embed", "object"]):
            raw_embed = tag.get("src") or tag.get("data")
            if not raw_embed:
                continue
            embed = self._accept_candidate(str(raw_embed), base_url, final_url)
            if not embed:
                continue
            if classify_media_url(embed) is not None:
                add(embed, _SRC_TAG)
            else:
                embeds.append(embed)

        # --------------------------------------------------------- data-* / a
        for tag in soup.find_all(True):
            for attr, val in tag.attrs.items():
                if not isinstance(val, str):
                    continue
                low_attr = attr.lower()
                if low_attr.startswith("data-") and val.strip():
                    # Só valores que pareçam URL de mídia (evita ruído).
                    if "://" in val or "//" in val or any(
                        ext in val.lower() for ext in (".m3u8", ".mpd", ".mp4", ".webm", ".mkv", ".m3u8")
                    ):
                        add(val, _SRC_DATA)
                elif low_attr == "href" and tag.name in ("a", "link"):
                    add(val, _SRC_DATA)

        # --------------------------------------------------------- JSON-LD
        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            text = script.string or script.get_text() or ""
            if not text.strip():
                continue
            state["ld_seen"] = True
            try:
                data = json.loads(text)
            except (ValueError, TypeError):
                data = None
            if data is not None:
                self._walk_json_ld(
                    data, add, state, lambda value: self._accept_candidate(
                        value, base_url, final_url
                    )
                )
            add_raw_text(text, _SRC_TAG)

        # ------------------------------------------- scripts inline e HTML bruto
        script_chunks: list[str] = []
        for script in soup.find_all("script"):
            text = script.string or script.get_text() or ""
            if text:
                script_chunks.append(text)
        for chunk in script_chunks:
            add_raw_text(chunk, _SRC_SCRIPT)

        raw_html = str(soup)
        add_raw_text(raw_html, _SRC_SCRIPT)

        # Atributos fora do padrão (ex.: srcset/JSON dentro de atributos).
        for tag in soup.find_all(True):
            for attr, val in tag.attrs.items():
                if isinstance(val, str) and len(val) > 8:
                    low_attr = attr.lower()
                    if low_attr not in ("style", "class", "id") and (
                        "://" in val or "\\/" in val or "base64" in val.lower()
                    ):
                        add_raw_text(val, _SRC_DATA)

        if not state.get("title") and html_title:
            state["title"] = html_title

    def _walk_json_ld(self, data, add, state: dict, accept_thumb) -> None:
        """Percorre JSON-LD/JSON de player procurando URLs de mídia."""
        if isinstance(data, dict):
            for key, value in data.items():
                lk = str(key).lower()
                if lk in ("thumbnailurl", "thumbnail", "image") and not state.get("thumbnail"):
                    thumb_value = value
                    if isinstance(value, dict):
                        thumb_value = value.get("url") or value.get("contentUrl") or ""
                    elif isinstance(value, list):
                        thumb_value = next(
                            (
                                item.get("url") or item.get("contentUrl") or ""
                                for item in value
                                if isinstance(item, dict)
                            ),
                            "",
                        )
                    if isinstance(thumb_value, str) and thumb_value.strip():
                        thumb = accept_thumb(thumb_value)
                        if thumb:
                            state["thumbnail"] = thumb
                    continue
                if isinstance(value, str):
                    if lk in (
                        "contenturl", "url", "embedurl", "video", "audio",
                        "streamurl", "src", "file", "source", "playlist",
                    ):
                        add(value, _SRC_TAG)
                    elif lk == "name" and not state.get("title") and value.strip():
                        state["title"] = value.strip()
                else:
                    self._walk_json_ld(value, add, state, accept_thumb)
        elif isinstance(data, list):
            for item in data:
                self._walk_json_ld(item, add, state, accept_thumb)
        elif isinstance(data, str) and data.lower().startswith(("http://", "https://")):
            add(data, _SRC_TAG)

    def discover(self, url: str) -> ScrapedMedia | None:
        """Descobre a melhor mídia da página (e de iframes de player)."""
        if not HAS_SCRAPER:
            log.warning("scraper indisponível: requests/bs4 não instalados")
            return None

        own_session = False
        session = self._session
        if session is None:
            session = requests.Session()
            own_session = True
        try:
            candidates: dict[str, _Candidate] = {}
            state: dict = {}
            counter = [0]
            visited: set[str] = set()
            pages_left = [self.max_pages]

            def crawl(page_url: str, depth: int, referer: str) -> tuple[str, str] | None:
                if pages_left[0] <= 0 or page_url in visited:
                    return None
                visited.add(page_url)
                pages_left[0] -= 1
                fetched = self._fetch_page(
                    page_url, session=session, initial_referer=referer
                )
                if fetched is None:
                    return None
                final_url, html = fetched
                soup = BeautifulSoup(html, "html.parser")
                base_url = final_url
                base_tag = soup.find("base", href=True)
                if base_tag:
                    candidate_base = self._candidate_url(str(base_tag.get("href")), final_url)
                    if candidate_base:
                        base_url = candidate_base
                local_candidates: dict[str, _Candidate] = {}
                embeds: list[str] = []
                self._collect_from_soup(
                    soup, final_url, base_url, depth,
                    local_candidates, state, embeds, counter,
                )
                for key, cand in local_candidates.items():
                    existing = candidates.get(key)
                    if existing is None or (
                        (_KIND_RANK.get(cand.kind, 9), cand.source_rank)
                        < (_KIND_RANK.get(existing.kind, 9), existing.source_rank)
                    ):
                        candidates[key] = cand
                if depth < self.max_depth:
                    for embed in embeds[: self.max_pages]:
                        if pages_left[0] <= 0:
                            break
                        if embed in visited:
                            continue
                        allowed, reason = redirect_allowed(
                            final_url, embed, allow_private=self.allow_private_redirects
                        )
                        if not allowed:
                            log.warning("scraper: iframe bloqueado (%s)", reason)
                            continue
                        crawl(embed, depth + 1, referer_for(embed, final_url))
                return final_url, html

            first = crawl(url, 0, "")
            if first is None:
                return None
            page_final = first[0]
            if not candidates:
                return None

            ranked = sorted(
                candidates.values(),
                key=lambda c: (
                    _KIND_RANK.get(c.kind, 9),
                    c.source_rank,
                    c.subtype_rank,
                    c.depth,
                    len(c.url),
                    c.order,
                ),
            )
            ordered_urls = [c.url for c in ranked]
            best = ranked[0]
            return ScrapedMedia(
                url=best.url,
                kind=best.kind,
                title=str(state.get("title") or ""),
                thumbnail=str(state.get("thumbnail") or ""),
                candidates=ordered_urls,
                page_url=page_final,
            )
        finally:
            if own_session:
                try:
                    session.close()
                except Exception:
                    pass

    def find(self, url: str) -> str | None:
        """Retorna a URL do stream (prioriza ``.m3u8``) ou ``None``."""
        media = self.discover(url)
        return media.url if media else None


def accept_media_candidate(
    value: str,
    base_url: str,
    page_url: str,
    *,
    allow_private: bool = False,
) -> str:
    """Normaliza e aplica a política de rede a uma URL candidata de mídia."""
    return HtmlMediaScraper(
        "", allow_private_redirects=allow_private
    )._accept_candidate(value, base_url, page_url)


__all__ = [
    "DIRECT_MEDIA_RE",
    "HAS_SCRAPER",
    "M3U8_RE",
    "HtmlMediaScraper",
    "ScrapedMedia",
    "accept_media_candidate",
    "classify_media_url",
]

"""Motor de download de UM link, executado em uma ``QThread`` própria.

Fluxo em camadas:
  1) ``yt-dlp`` direto na URL original;
  2) se falhar -> raspa o HTML (``requests`` + ``BeautifulSoup``) buscando
     ``.m3u8``/link direto e repete o ``yt-dlp``;
  3) fallback final: ``ffmpeg -c copy`` no manifesto ``.m3u8``.

Todo o trabalho bloqueante roda nesta thread; sinais são entregues com
segurança à thread principal pelo Qt.
"""

from __future__ import annotations

import glob
import logging
import os
import queue
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from urllib.parse import unquote, urljoin, urlsplit

from PySide6.QtCore import QObject, Signal

from . import config
from .catalog import Catalog
from .compress import (
    CompressionSettings,
    analyze,
    build_args,
    probe_media,
    skip_reason,
    validate_output_quality,
    validate_visual_quality,
)
from .config import USER_AGENT
from .engines import (
    DEFAULT_ENGINE,
    EngineSpec,
    find_tool_binary,
    get_engine,
    tool_argv,
)
from .formats import (
    AUDIO_CONTAINERS,
    CODECS,
    COMPRESS_LEVELS,
    CRF,
    DEFAULT_AUDIO_CONTAINER,
    DEFAULT_VIDEO_CONTAINER,
    NAMING_MODES,
)
from .i18n import translator
from .integrity import (
    FileGuard,
    atomic_replace,
    build_completion,
    find_completion_by_source,
    read_completion,
    release_output_path,
    reserve_output_path,
    sha256_file,
    verify_completion,
    write_completion,
)
from .media import fetch_manifest_text, identity_with_manifest
from .naming import resolve_existing_file, shorten_name, url_digest
from .netpolicy import (
    UrlPolicyError,
    redirect_allowed,
    referer_for,
    sanitize_referer,
    validate_http_url,
)
from .services.browser import discover_with_browser
from .services.procutils import (
    extract_thumbnail,
    probe_duration,
    spawn_kwargs,
    terminate_tree,
    which,
)
from .services.scraper import (
    AUDIO_EXT,
    VIDEO_EXT,
    HtmlMediaScraper,
    ScrapedMedia,
    classify_media_url,
)
from .status import Status

log = logging.getLogger("hlsdl")

PROGRESS_RE = re.compile(
    r"\[download\]\s+([\d.]+)%\s+of\s+~?\s*([\d.]+\s*\w+(?:/\w+)?)"
    r"(?:.*?at\s+([\d.]+\s*\w+/s))?(?:\s+ETA\s+(\S+))?.*"
)
FFMPEG_TIME_RE = re.compile(r"time=(\d+):(\d+):([\d.]+)")
FFMPEG_SIZE_RE = re.compile(r"size=\s*([\d.]\w+)")
FFMPEG_SPEED_RE = re.compile(r"speed=\s*([\d.]+x)")
GENERIC_PROGRESS_RE = re.compile(r"(\d{1,3}(?:[.,]\d+)?)\s*%")
TITLE_PREFIX = "__HSLDL_TITLE__"

# Tempo (s) sem nenhuma linha nova do ffmpeg antes de considerá-lo travado.
FFMPEG_STALL_TIMEOUT = 180.0

# Limite da miniatura baixada da página (bytes).
MAX_THUMB_BYTES = 4 * 1024 * 1024

_KNOWN_MEDIA_EXTS = frozenset(
    ext.lstrip(".") for ext in (VIDEO_EXT + AUDIO_EXT)
) | frozenset({"m3u8", "mpd"})
_CTYPE_EXT = {
    "video/mp4": "mp4",
    "video/webm": "webm",
    "video/x-matroska": "mkv",
    "video/quicktime": "mov",
    "video/x-flv": "flv",
    "video/mp2t": "ts",
    "video/x-msvideo": "avi",
    "video/3gpp": "3gp",
    "video/ogg": "ogv",
    "audio/mpeg": "mp3",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
    "audio/aac": "aac",
    "audio/ogg": "ogg",
    "audio/opus": "opus",
    "audio/flac": "flac",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
}
# Extensões que nunca são o vídeo/áudio final de um motor CLI.
_NON_MEDIA_SUFFIXES = (
    ".part", ".ytdl", ".tmp", ".temp", ".aria2", ".json", ".txt", ".nfo",
    ".description", ".vtt", ".srt", ".ass", ".ssa", ".jpg", ".jpeg", ".png",
    ".webp", ".gif", ".bmp", ".svg", ".mhtml", ".sqlite", ".db", ".log",
)


class DownloadWorker(QObject):
    """Processa um único link e reporta o progresso por sinais."""

    statusChanged = Signal(str)                 # texto do estado (Status.value)
    progressChanged = Signal(float, str, str)   # %, velocidade, tamanho
    titleChanged = Signal(str)                  # título detectado
    succeeded = Signal(str, str)                # url, caminho final
    failed = Signal(str, str)                   # url, mensagem
    cancelled = Signal(str)                     # url
    finished = Signal()                         # fim do run()
    thumbnailReady = Signal(str)                # caminho da miniatura

    def __init__(
        self,
        url: str,
        outdir: str,
        use_ffmpeg_hls: bool = True,
        cookies: str = "",
        limit_rate: str = "",
        fragments: int = 1,
        format_mode: str = "video_audio",
        quality: str = "best",
        container: str = "mp4",
        codec: str = "copy",
        compress_level: str = "medium",
        naming_mode: str = "id",
        engine: str = DEFAULT_ENGINE,
        custom_command: str = "",
        browser_block_ads: bool = True,
        browser_light_mode: bool = False,
        translate: Callable[..., str] | None = None,
        catalog_path: str | None = None,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self.url = url
        self.outdir = outdir
        self.use_ffmpeg_hls = use_ffmpeg_hls
        self.cookies = cookies or ""
        self.limit_rate = limit_rate or ""
        self.fragments = max(1, int(fragments))
        self.format_mode = format_mode or "video_audio"
        self.quality = quality or "best"
        if self.format_mode == "audio_only" and container not in AUDIO_CONTAINERS:
            container = DEFAULT_AUDIO_CONTAINER
        self.container = container or DEFAULT_VIDEO_CONTAINER
        self.codec = codec if codec in CODECS else "copy"
        self.compress_level = compress_level if compress_level in COMPRESS_LEVELS else "medium"
        self.naming_mode = naming_mode if naming_mode in NAMING_MODES else "id"
        self.engine = get_engine(engine).key
        self.custom_command = (custom_command or "").strip()
        self.browser_block_ads = bool(browser_block_ads)
        self.browser_light_mode = bool(browser_light_mode)
        self.catalog_path = catalog_path
        self._t = translate or translator("pt")
        self._cancel = False
        self._proc: subprocess.Popen | None = None
        self._stdout_tail: list[str] = []
        self._metadata_title = False
        self._identity: dict | None = None
        self._discovered: ScrapedMedia | None = None
        self._discover_done = False
        self._thumb_emitted = False

    # ------------------------------------------------------------------ API
    def cancel(self) -> None:
        """Solicita cancelamento (thread-safe: marca flag e mata o processo)."""
        self._cancel = True
        proc = self._proc
        if proc is not None:
            terminate_tree(proc)

    # ----------------------------------------------------- ponto de entrada
    def run(self) -> None:
        result: object = ""
        try:
            self.statusChanged.emit(Status.ANALYZING.value)
            self.progressChanged.emit(0.0, "—", "—")
            log.info(
                "INICIO url=%s outdir=%s engine=%s",
                self.url, self.outdir, self.engine,
            )
            try:
                validate_http_url(self.url)
            except UrlPolicyError as exc:
                self.failed.emit(
                    self.url,
                    self._t("err_invalid_url", reason=exc.reason),
                )
                self.finished.emit()
                return

            if not self._cancel:
                identity = self._source_identity()
                source_key = str(identity.get("key") or "")
                existing = ""
                if self.catalog_path and source_key:
                    entry = Catalog(self.catalog_path).find_by_source(
                        source_key, kind="download"
                    )
                    if entry and os.path.isfile(entry.path):
                        existing = entry.path
                if not existing:
                    existing = find_completion_by_source(
                        self.outdir, source_key, kind="download"
                    )
                if existing:
                    ok, _reason = verify_completion(existing, full_hash=True)
                    if ok:
                        log.info("identidade já baixada; reutilizando %s", existing)
                        self._succeed(existing)
                        return
                ok, result = self._run_primary_engine(self.url)
                log.info("motor %s direto: ok=%s result=%r", self.engine, ok, result)
                if ok:
                    self._succeed(result)
                    return

            if self._cancel:
                self.cancelled.emit(self.url)
                self.finished.emit()
                return

            primary_error = result if isinstance(result, str) else ""

            # ---- Motor escolhido falhou: tenta o yt-dlp padrão ----
            if self.engine != DEFAULT_ENGINE and not self._cancel:
                ok_alt, result_alt = self._run_ytdlp(
                    self.url, engine_key=DEFAULT_ENGINE
                )
                log.info(
                    "yt-dlp padrão (fallback de %s): ok=%s result=%r",
                    self.engine, ok_alt, result_alt,
                )
                if ok_alt:
                    self._succeed(result_alt)
                    return
                if self._cancel:
                    self.cancelled.emit(self.url)
                    self.finished.emit()
                    return
                if not primary_error and isinstance(result_alt, str):
                    primary_error = result_alt

            # ---- Fallback: raspar o HTML da página ----
            self.statusChanged.emit(Status.ANALYZING.value)
            self.progressChanged.emit(0.0, "—", "—")
            media = self._discover(self.url)
            candidate = media.url if media else None
            log.info("scraper: candidate=%r", candidate)
            if media:
                self._apply_scraped_metadata(media)
            if candidate:
                try:
                    validate_http_url(candidate)
                except UrlPolicyError as exc:
                    log.warning("scraper: candidato rejeitado (%s)", exc.reason)
                    candidate = None
            if self._cancel:
                self.cancelled.emit(self.url)
                self.finished.emit()
                return

            last_error = primary_error
            found_any = False
            if candidate:
                found_any = True
                # ---- Tenta o candidato principal e alternativas raspadas ----
                candidates = [candidate]
                for extra in (media.candidates if media else []) or []:
                    if extra and extra not in candidates:
                        candidates.append(extra)
                ok2, last_error = self._attempt_candidates(candidates, media, last_error)
                if ok2:
                    self._succeed(last_error)
                    return
                if self._cancel:
                    self.cancelled.emit(self.url)
                    self.finished.emit()
                    return

            # ---- Fallback final: renderiza a página no navegador do sistema ----
            if not self._cancel:
                browser_media = self._discover_with_browser()
                if browser_media and browser_media.url:
                    found_any = True
                    log.info(
                        "navegador: candidate=%r (%d candidato(s))",
                        browser_media.url, len(browser_media.candidates),
                    )
                    self._discovered = browser_media
                    self._apply_scraped_metadata(browser_media)
                    browser_candidates = list(browser_media.candidates or [])
                    if browser_media.url not in browser_candidates:
                        browser_candidates.insert(0, browser_media.url)
                    ok3b, last_error = self._attempt_candidates(
                        browser_candidates, browser_media, last_error
                    )
                    if ok3b:
                        self._succeed(last_error)
                        return

            if self._cancel:
                self.cancelled.emit(self.url)
                self.finished.emit()
                return
            if not found_any:
                msg = primary_error or self._t("err_download")
                self.failed.emit(self.url, self._t("err_no_stream", msg=msg))
            else:
                self.failed.emit(self.url, last_error or self._t("err_download"))
            self.finished.emit()
        except Exception as exc:  # erro inesperado não pode matar a thread
            log.exception("erro inesperado no worker")
            self.failed.emit(self.url, self._t("err_unexpected", err=exc))
            self.finished.emit()

    # --------------------------------------------------- motores de download
    def _run_primary_engine(self, target: str) -> tuple[bool, str]:
        """Executa o motor escolhido nas configurações."""
        spec = get_engine(self.engine)
        if spec.kind == "ytdlp":
            return self._run_ytdlp(target)
        if spec.kind == "cli":
            return self._run_cli_engine(spec, target)
        if spec.kind == "direct":
            media_target = target
            referer = ""
            if classify_media_url(target) is None:
                # aria2c/wget só baixam mídia direta; para páginas, resolve
                # primeiro o stream embutido (o mesmo scraper do fallback).
                media = self._discover(target)
                if media and media.url:
                    media_target = media.url
                    referer = referer_for(media_target, target)
                    self._apply_scraped_metadata(media)
                else:
                    return False, self._t("err_download")
            info = classify_media_url(media_target)
            kind = info[0] if info else ""
            if kind in ("hls", "dash") and self.use_ffmpeg_hls:
                # aria2c/wget baixariam apenas o texto da playlist.
                return self._run_ffmpeg(media_target)
            return self._run_direct_engine(spec, media_target, referer=referer)
        if spec.kind == "custom":
            return self._run_custom(target)
        return self._run_ytdlp(target)

    def _discover(self, url: str) -> ScrapedMedia | None:
        """Raspa a página uma única vez e reaproveita o resultado."""
        if self._discover_done:
            return self._discovered
        self._discover_done = True
        try:
            self._discovered = HtmlMediaScraper(USER_AGENT).discover(url)
        except Exception:
            log.exception("scraper falhou")
            self._discovered = None
        return self._discovered

    def _discover_with_browser(self) -> ScrapedMedia | None:
        """Fallback final: renderiza a página no navegador do sistema."""
        try:
            return discover_with_browser(
                self.url,
                user_agent=USER_AGENT,
                block_ads=self.browser_block_ads,
                light_mode=self.browser_light_mode,
            )
        except Exception:
            log.exception("fallback de navegador falhou")
            return None

    def _attempt_candidates(
        self,
        candidates: list[str],
        media: ScrapedMedia | None,
        last_error: str,
    ) -> tuple[bool, str]:
        """Tenta cada candidato (yt-dlp → ffmpeg/HTTP direto) até um funcionar.

        Retorna ``(True, caminho)`` no primeiro sucesso ou ``(False, erro)``.
        """
        for index, cand in enumerate(candidates[:4]):
            if self._cancel:
                break
            try:
                validate_http_url(cand)
            except UrlPolicyError as exc:
                log.warning(
                    "scraper: candidato %d rejeitado (%s)", index, exc.reason
                )
                continue
            referer = referer_for(cand, self.url)
            ok2, result2 = self._run_ytdlp(
                cand, referer=referer, engine_key=DEFAULT_ENGINE
            )
            log.info(
                "yt-dlp no candidato %d: ok=%s result=%r", index, ok2, result2
            )
            if ok2:
                return True, result2
            if self._cancel:
                break
            if isinstance(result2, str) and result2:
                last_error = result2
            kind_info = classify_media_url(cand)
            kind = (
                kind_info[0] if kind_info
                else (media.kind if media and cand == media.url else "")
            )
            is_manifest = (
                kind in ("hls", "dash")
                or ".m3u8" in cand.lower()
                or ".mpd" in cand.lower()
            )
            if is_manifest and self.use_ffmpeg_hls:
                ok3, result3 = self._run_ffmpeg(cand)
                log.info(
                    "ffmpeg fallback (%d): ok=%s result=%r", index, ok3, result3
                )
                if ok3:
                    return True, result3
                if self._cancel:
                    break
                if isinstance(result3, str) and result3:
                    last_error = (
                        f"{last_error} | ffmpeg: {result3}"
                        if last_error else result3
                    )
            elif kind in ("video", "audio"):
                ok4, result4 = self._run_http_download(cand, referer=referer)
                log.info(
                    "download direto (%d): ok=%s result=%r", index, ok4, result4
                )
                if ok4:
                    return True, result4
                if self._cancel:
                    break
                if isinstance(result4, str) and result4:
                    last_error = result4
        return False, last_error

    def _apply_scraped_metadata(self, media: ScrapedMedia) -> None:
        """Exibe título/miniatura da página antes do arquivo existir."""
        if media.title and not self._metadata_title:
            self._metadata_title = True
            self.titleChanged.emit(media.title)
        if media.thumbnail and not self._thumb_emitted:
            thumb = self._cache_thumbnail(
                media.thumbnail, media.page_url or self.url
            )
            if thumb:
                self._thumb_emitted = True
                self.thumbnailReady.emit(thumb)

    def _cache_thumbnail(self, thumb_url: str, page_url: str = "") -> str:
        """Baixa a miniatura da página para a pasta temporária de thumbs."""
        try:
            validate_http_url(thumb_url)
        except UrlPolicyError:
            return ""
        try:
            import requests
        except ImportError:
            return ""
        current = thumb_url
        try:
            with requests.Session() as session:
                for _hop in range(4):
                    validate_http_url(current)
                    headers = {"User-Agent": USER_AGENT}
                    # Referer é recalculado por salto: um redirect para outro
                    # host não pode receber a origem da página de origem.
                    hop_referer = (
                        referer_for(current, page_url) if page_url else ""
                    )
                    if hop_referer:
                        headers["Referer"] = hop_referer
                    with session.get(
                        current,
                        headers=headers,
                        timeout=(5, 15),
                        allow_redirects=False,
                        stream=True,
                    ) as response:
                        status = response.status_code
                        if status in (301, 302, 303, 307, 308):
                            location = response.headers.get("Location") or ""
                            if not location:
                                return ""
                            nxt = urljoin(current, location)
                            allowed, _reason = redirect_allowed(current, nxt)
                            if not allowed:
                                return ""
                            current = nxt
                            continue
                        if status != 200:
                            return ""
                        ctype = (
                            (response.headers.get("Content-Type") or "")
                            .split(";", 1)[0].strip().lower()
                        )
                        if ctype and not ctype.startswith("image/"):
                            return ""
                        data = bytearray()
                        for chunk in response.iter_content(65536):
                            if not chunk:
                                continue
                            data.extend(chunk)
                            if len(data) > MAX_THUMB_BYTES:
                                return ""
                        if not data:
                            return ""
                        head = bytes(data[:16])
                        ext = ".jpg"
                        if ctype == "image/png" or head.startswith(b"\x89PNG\r\n\x1a\n"):
                            ext = ".png"
                        elif ctype == "image/webp" or (
                            head[:4] == b"RIFF" and head[8:12] == b"WEBP"
                        ):
                            ext = ".webp"
                        elif ctype == "image/gif" or head[:6] in (b"GIF87a", b"GIF89a"):
                            ext = ".gif"
                        folder = config.thumbs_dir()
                        os.makedirs(folder, exist_ok=True)
                        target = os.path.join(
                            folder, f"thumb_{url_digest(thumb_url)}{ext}"
                        )
                        tmp = target + f".part.{uuid.uuid4().hex[:8]}"
                        with open(tmp, "wb") as handle:
                            handle.write(bytes(data))
                        os.replace(tmp, target)
                        return target
        except Exception as exc:
            log.info("miniatura da página ignorada (%s)", type(exc).__name__)
        return ""

    def _run_cli_engine(
        self, spec: EngineSpec, target: str, referer: str | None = None
    ) -> tuple[bool, str]:
        """Motores CLI (gallery-dl, you-get, get-sauce, svtplay-dl).

        Baixam para uma pasta temporária dentro de ``outdir`` e o maior
        arquivo de mídia produzido é publicado com o nome final escolhido.
        """
        try:
            validate_http_url(target)
        except UrlPolicyError as exc:
            return False, self._t("err_invalid_url", reason=exc.reason)
        argv = tool_argv(spec)
        if not argv:
            tool = spec.bins[0] if spec.bins else spec.key
            return False, self._t("err_engine_tool_missing", tool=tool)
        os.makedirs(self.outdir, exist_ok=True)
        staging = self._make_staging(spec.key)
        try:
            cmd = list(argv) + self._cli_engine_args(
                spec.key, target, referer or "", staging
            )
            log.info("motor %s: %d argumentos", spec.key, len(cmd))
            ok, err = self._run_process(cmd, generic=True)
            if not ok:
                return False, err
            produced = self._find_output_file(staging)
            if not produced:
                return False, self._t("err_engine_no_output", engine=spec.key)
            return self._publish_engine_output(produced, target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def _cli_engine_args(
        self, key: str, target: str, referer: str, staging: str
    ) -> list[str]:
        cookie_file = ""
        if self.cookies.startswith("file:"):
            path = self.cookies[len("file:"):].strip()
            if path and os.path.isfile(path):
                cookie_file = path
        browser = ""
        if self.cookies.startswith("browser:"):
            browser = self.cookies[len("browser:"):].strip().lower()
        safe_ref = sanitize_referer(referer) if referer else ""
        if key == "gallery-dl":
            args = ["--no-mtime", "--no-part", "--retries", "3", "-d", staging]
            if cookie_file:
                args += ["-C", cookie_file]
            elif browser:
                args += ["--cookies-from-browser", browser]
            if self.limit_rate:
                args += ["--limit-rate", self.limit_rate]
            args.append(target)
            return args
        if key == "you-get":
            args = ["-o", staging, "--no-caption", "-t", "60"]
            if cookie_file:
                args += ["-c", cookie_file]
            args.append(target)
            return args
        if key == "getsauce":
            args = ["-O", staging, "-q", "-T", "15"]
            args.append(target)
            return args
        if key == "svtplay-dl":
            args = ["-o", staging, "--force"]
            if safe_ref:
                args += ["--http-header", f"Referer={safe_ref}"]
            if cookie_file:
                header = self._ffmpeg_cookie_header(target)
                if header:
                    args += ["--cookies", header.replace("; ", ";")]
            args.append(target)
            return args
        return [target]

    def _run_direct_engine(
        self, spec: EngineSpec, target: str, referer: str = ""
    ) -> tuple[bool, str]:
        """Baixadores HTTP diretos (aria2c/wget)."""
        try:
            validate_http_url(target)
        except UrlPolicyError as exc:
            return False, self._t("err_invalid_url", reason=exc.reason)
        argv = tool_argv(spec)
        if not argv:
            tool = spec.bins[0] if spec.bins else spec.key
            return False, self._t("err_engine_tool_missing", tool=tool)
        os.makedirs(self.outdir, exist_ok=True)
        staging = self._make_staging(spec.key)
        try:
            out_name = "download"
            out_file = os.path.join(staging, out_name)
            cmd = list(argv)
            cookie_header = self._ffmpeg_cookie_header(target)
            if spec.key == "aria2c":
                cmd += [
                    "--dir", staging,
                    "--out", out_name,
                    "--allow-overwrite=true",
                    "--auto-file-renaming=false",
                    "--max-tries=3",
                    "--retry-wait=2",
                    "--summary-interval=1",
                    "--console-log-level=notice",
                    "--download-result=hide",
                    "--user-agent", USER_AGENT,
                ]
                if referer:
                    safe_ref = sanitize_referer(referer)
                    if safe_ref:
                        cmd += ["--referer", safe_ref]
                if cookie_header:
                    cmd += ["--header", f"Cookie: {cookie_header}"]
                if self.limit_rate:
                    cmd += [f"--max-download-limit={self.limit_rate}"]
            else:  # wget
                cmd += [
                    "--output-document=" + out_file,
                    "--tries=3",
                    "--timeout=20",
                    "--progress=dot:mega",
                    "--user-agent=" + USER_AGENT,
                ]
                if referer:
                    safe_ref = sanitize_referer(referer)
                    if safe_ref:
                        cmd += ["--referer=" + safe_ref]
                if cookie_header:
                    cmd += ["--header=Cookie: " + cookie_header]
                if self.limit_rate:
                    cmd += ["--limit-rate=" + self.limit_rate]
            cmd.append(target)
            log.info("motor %s: %d argumentos", spec.key, len(cmd))
            ok, err = self._run_process(cmd, generic=True)
            if not ok:
                return False, err
            produced = self._find_output_file(staging)
            if not produced:
                return False, self._t("err_engine_no_output", engine=spec.key)
            return self._publish_engine_output(produced, target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def _run_custom(self, target: str) -> tuple[bool, str]:
        """Comando definido pelo usuário com placeholders seguros."""
        try:
            validate_http_url(target)
        except UrlPolicyError as exc:
            return False, self._t("err_invalid_url", reason=exc.reason)
        command = (self.custom_command or "").strip()
        if not command:
            return False, self._t("err_custom_empty")
        tokens = self._split_command(command)
        if not tokens:
            return False, self._t("err_custom_empty")
        os.makedirs(self.outdir, exist_ok=True)
        staging = self._make_staging("custom")
        try:
            referer = sanitize_referer(self.url) if self.url else ""
            cookie_file = ""
            if self.cookies.startswith("file:"):
                path = self.cookies[len("file:"):].strip()
                if path and os.path.isfile(path):
                    cookie_file = path
            placeholders = {
                "{url}": target,
                "{outdir}": staging,
                "{cookies}": cookie_file,
                "{referer}": referer or "",
            }
            cmd: list[str] = []
            for token in tokens:
                value = token
                for marker, replacement in placeholders.items():
                    value = value.replace(marker, replacement)
                cmd.append(value)
            log.info("motor custom: %d argumentos", len(cmd))
            ok, err = self._run_process(cmd, generic=True)
            if not ok:
                return False, err
            produced = self._find_output_file(staging)
            if not produced:
                return False, self._t("err_engine_no_output", engine="custom")
            return self._publish_engine_output(produced, target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    @staticmethod
    def _split_command(command: str) -> list[str]:
        if os.name == "nt":
            tokens = shlex.split(command, posix=False)
            cleaned: list[str] = []
            for token in tokens:
                if (
                    len(token) >= 2
                    and token[0] == token[-1]
                    and token[0] in ("'", '"')
                ):
                    token = token[1:-1]
                cleaned.append(token)
            return cleaned
        return shlex.split(command, posix=True)

    def _make_staging(self, key: str) -> str:
        safe_key = re.sub(r"[^a-z0-9_-]", "_", key.lower())
        staging = os.path.join(
            self.outdir, f".hlsdl_{safe_key}_{uuid.uuid4().hex[:8]}"
        )
        os.makedirs(staging, exist_ok=True)
        return staging

    def _find_output_file(self, folder: str) -> str:
        """Maior arquivo de mídia produzido na pasta temporária do motor."""
        best = ""
        best_size = 0
        fallback = ""
        fallback_size = 0
        for root, _dirs, files in os.walk(folder):
            for name in files:
                path = os.path.join(root, name)
                lower = name.lower()
                if lower.endswith(_NON_MEDIA_SUFFIXES):
                    continue
                try:
                    size = os.path.getsize(path)
                except OSError:
                    continue
                if size <= 0:
                    continue
                ext = os.path.splitext(lower)[1].lstrip(".")
                if ext in _KNOWN_MEDIA_EXTS:
                    if size > best_size:
                        best, best_size = path, size
                elif size > fallback_size:
                    fallback, fallback_size = path, size
        return best or fallback

    def _publish_engine_output(
        self, produced: str, target: str
    ) -> tuple[bool, str]:
        """Move a saída validada do motor para o nome final em ``outdir``."""
        if not produced or not os.path.isfile(produced) or os.path.getsize(produced) <= 0:
            return False, self._t("err_download")
        if self._looks_like_non_video(produced):
            return False, self._t(
                "err_invalid_download", path=os.path.basename(produced)
            )
        ext = self._media_extension(produced)
        out_path = self._output_path_for(target, ext)
        try:
            os.makedirs(self.outdir, exist_ok=True)
            os.replace(produced, out_path)
        except OSError as exc:
            log.warning("não foi possível mover a saída do motor: %s", exc)
            return False, self._t("err_download")
        return True, out_path

    def _output_path_for(self, target: str, ext: str, title: str = "") -> str:
        ext = (ext or "mp4").lstrip(".").lower()
        digest = url_digest(target)
        if self.naming_mode == "title":
            title = title or (
                self._discovered.title if self._discovered else ""
            ) or ""
            stem = self._safe_title(title)
            if stem:
                return os.path.join(self.outdir, f"{stem} [{digest}].{ext}")
        return os.path.join(self.outdir, f"vid_{digest}.{ext}")

    @staticmethod
    def _safe_title(title: str) -> str:
        text = re.sub(
            r'[?*<>|":/\\\x00-\x1f\uFF1F\uFF0A\uFF1C\uFF1E\uFF5C\uFF02\uFF1A\uFF0F]+',
            " ",
            title or "",
        )
        text = re.sub(r"\s+", " ", text).strip(" .")
        return text[:80].rstrip(" .")

    def _media_extension(self, path: str) -> str:
        base_ext = os.path.splitext(path)[1].lower().lstrip(".")
        if base_ext in _KNOWN_MEDIA_EXTS:
            return base_ext
        try:
            with open(path, "rb") as handle:
                head = handle.read(64)
        except OSError:
            head = b""
        if len(head) >= 12 and head[4:8] == b"ftyp":
            return "m4a" if head[8:12] in (b"M4A ", b"M4B ") else "mp4"
        if head[:4] == b"\x1aE\xdf\xa3":
            return "webm" if b"webm" in head.lower() else "mkv"
        if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
            return "avi"
        if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
            return "wav"
        if head[:4] == b"OggS":
            return "ogg"
        if head[:4] == b"fLaC":
            return "flac"
        if head[:3] == b"FLV":
            return "flv"
        if head[:1] == b"\x47":
            return "ts"
        if head.startswith(b"ID3") or (
            len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0
        ):
            return "mp3"
        return "mp4"

    @staticmethod
    def _extension_from_media(url: str, ctype: str) -> str:
        if ctype in _CTYPE_EXT:
            return _CTYPE_EXT[ctype]
        try:
            path = unquote(urlsplit(url).path or "").lower()
        except ValueError:
            path = ""
        ext = os.path.splitext(path)[1].lstrip(".")
        if ext in _KNOWN_MEDIA_EXTS:
            return ext
        return "mp4"

    @staticmethod
    def _parse_rate(rate: str) -> float:
        if not rate:
            return 0.0
        match = re.match(
            r"^\s*(\d+(?:\.\d+)?)\s*([kmgt]?)i?b?\s*$",
            str(rate).strip().lower(),
        )
        if not match:
            return 0.0
        value = float(match.group(1))
        mult = {
            "": 1.0,
            "k": 1024.0,
            "m": 1024.0 ** 2,
            "g": 1024.0 ** 3,
            "t": 1024.0 ** 4,
        }[match.group(2)]
        return value * mult

    @staticmethod
    def _format_bytes(value: float) -> str:
        n = float(max(0.0, value))
        for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
            if n < 1024 or unit == "TiB":
                return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
            n /= 1024
        return f"{n:.1f} TiB"

    def _run_http_download(
        self, media_url: str, referer: str = ""
    ) -> tuple[bool, str]:
        """Fallback final para mídia direta (mp4/webm/mp3...) via requests."""
        try:
            validate_http_url(media_url)
        except UrlPolicyError as exc:
            return False, self._t("err_invalid_url", reason=exc.reason)
        try:
            import requests
        except ImportError:
            return False, self._t("err_download")
        os.makedirs(self.outdir, exist_ok=True)
        session = requests.Session()
        response = None
        temp = ""
        try:
            current = media_url
            for _hop in range(6):
                validate_http_url(current)
                # Cabeçalhos por salto: Cookie e Referer nunca seguem para
                # outra origem em um redirecionamento (CDN/redirector).
                headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
                hop_referer = referer_for(current, referer) if referer else ""
                if hop_referer:
                    headers["Referer"] = hop_referer
                cookie_header = self._ffmpeg_cookie_header(current)
                if cookie_header:
                    headers["Cookie"] = cookie_header
                response = session.get(
                    current,
                    headers=headers,
                    timeout=(10, 30),
                    allow_redirects=False,
                    stream=True,
                )
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("Location") or ""
                    response.close()
                    response = None
                    if not location:
                        return False, self._t("err_download")
                    nxt = urljoin(current, location)
                    allowed, reason = redirect_allowed(current, nxt)
                    if not allowed:
                        log.warning("redirecionamento bloqueado (%s)", reason)
                        return False, self._t("err_invalid_url", reason=reason)
                    current = nxt
                    continue
                break
            if response is None:
                return False, self._t("err_download")
            if response.status_code not in (200, 206):
                return False, self._t(
                    "err_process_code", code=response.status_code
                )
            ctype = (
                (response.headers.get("Content-Type") or "")
                .split(";", 1)[0].strip().lower()
            )
            if ctype in (
                "text/html", "application/xhtml+xml", "application/json",
                "application/xml", "text/xml", "text/plain",
            ):
                return False, self._t("err_download")
            ext = self._extension_from_media(media_url, ctype)
            out_path = self._output_path_for(media_url, ext)
            if os.path.exists(out_path) and read_completion(out_path) is not None:
                ok_existing, _reason = verify_completion(out_path, full_hash=True)
                if ok_existing:
                    return True, out_path
            total = 0
            try:
                total = int(response.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                total = 0
            temp = out_path + f".part.{uuid.uuid4().hex[:10]}"
            self.statusChanged.emit(Status.DOWNLOADING.value)
            self.progressChanged.emit(0.0, "—", "—")
            rate = self._parse_rate(self.limit_rate)
            downloaded = 0
            started = time.time()
            last_emit = 0.0
            with open(temp, "wb") as handle:
                for chunk in response.iter_content(64 * 1024):
                    if self._cancel:
                        handle.close()
                        self._safe_remove(temp)
                        return False, self._t("err_cancelled")
                    if not chunk:
                        continue
                    handle.write(chunk)
                    downloaded += len(chunk)
                    now = time.time()
                    if now - last_emit >= 0.25 or (total and downloaded >= total):
                        last_emit = now
                        elapsed = max(0.001, now - started)
                        speed = downloaded / elapsed
                        pct = (
                            min(99.0, downloaded / total * 100.0)
                            if total else 0.0
                        )
                        self.progressChanged.emit(
                            pct,
                            f"{self._format_bytes(speed)}/s",
                            self._format_bytes(total or downloaded),
                        )
                    if rate > 0:
                        remaining = downloaded / rate - (now - started)
                        while remaining > 0 and not self._cancel:
                            time.sleep(min(0.2, remaining))
                            remaining -= 0.2
            if self._cancel:
                self._safe_remove(temp)
                return False, self._t("err_cancelled")
            if os.path.getsize(temp) <= 0:
                self._safe_remove(temp)
                return False, self._t("err_download")
            if self._looks_like_non_video(temp):
                self._safe_remove(temp)
                return False, self._t("err_download")
            real_ext = self._media_extension(temp)
            if real_ext and real_ext != ext:
                out_path = self._output_path_for(media_url, real_ext)
            try:
                os.replace(temp, out_path)
            except OSError:
                self._safe_remove(temp)
                return False, self._t("err_download")
            return True, out_path
        except Exception as exc:
            log.info("download direto falhou (%s)", type(exc).__name__)
            if temp:
                self._safe_remove(temp)
            return False, self._t("err_download")
        finally:
            if response is not None:
                try:
                    response.close()
                except Exception:
                    pass
            try:
                session.close()
            except Exception:
                pass

    # --------------------------------------------------- download via yt-dlp
    def _output_template(self, target: str) -> tuple[str, str]:
        """Devolve ``(name_base, template)`` conforme o modo de nome escolhido.

        - ``id``: ``vid_<hash da URL>`` (estável, sem caracteres especiais);
        - ``title``: ``%(title).120B`` (título vindo da página/metadados; o
          yt-dlp sanitiza com ``--windows-filenames``).
        """
        name_base = f"vid_{url_digest(target)}"
        if self.naming_mode == "title":
            # O ID evita colisão entre vídeos diferentes com o mesmo título
            # (o yt-dlp com --no-overwrites pularia o segundo download).
            return name_base, os.path.join(
                self.outdir, "%(title).100B [%(id)s].%(ext)s"
            )
        return name_base, os.path.join(self.outdir, f"{name_base}.%(ext)s")

    def _format_args(self) -> list[str]:
        """Seleção de formato/qualidade/contêiner conforme o modo escolhido.

        - ``video_audio``: melhor vídeo + melhor áudio (padrão);
        - ``video_only``:  melhor vídeo, sem áudio;
        - ``audio_only``:  extrai somente o áudio no formato escolhido.

        ``quality`` limita a altura (ex.: ``1080``); ``best`` não limita.
        ``container`` define o contêiner de saída (mp4/mkv/webm/avi/mov ou
        formato de áudio como mp3/m4a/flac).
        """
        if self.format_mode == "audio_only":
            return [
                "-f", "ba/b",
                "-x", "--audio-format", self.container,
                "--audio-quality", "0",
            ]
        height = "" if self.quality in ("", "best") else f"[height<={self.quality}]"
        if self.format_mode == "video_only":
            # Sem o fallback /b: ele pode ser um formato combinado com áudio
            # e violaria a escolha "apenas vídeo". Se não existir vídeo puro,
            # o yt-dlp reporta erro — melhor que entregar o arquivo errado.
            selector = f"bv*{height}"
        elif height:
            # O fallback também respeita a altura escolhida. Antes, /b podia
            # baixar 4K mesmo com 1080p selecionado.
            selector = f"bv*{height}+ba/b{height}"
        else:
            selector = "bv*+ba/b"
        return [
            "-f", selector,
            "--merge-output-format", self.container,
            "--remux-video", self.container,
        ]

    def _find_media_in_html(self) -> str | None:
        """Compat: raspa o HTML da URL original (usado por scripts/testes)."""
        return HtmlMediaScraper(USER_AGENT).find(self.url)

    # --------------------------------------------------------- identity/integrity
    def _source_identity(self, media_url: str | None = None) -> dict:
        """Stable identity for the original URL or the discovered manifest."""
        if self._identity is not None and media_url is None:
            return self._identity
        target = media_url or self.url
        manifest = None
        if ".m3u8" in target.lower():
            manifest = fetch_manifest_text(target)
        identity = identity_with_manifest(target, manifest)
        if media_url is None:
            self._identity = identity
        return identity

    def _finalize_download(self, path: str, *, media_url: str | None = None) -> str:
        """Validate a finished download and write its completion sidecar.

        An unreadable file is preserved for inspection under ``*.invalid`` but
        is not reported as a successful download.  A valid sidecar makes a
        later retry idempotent.
        """
        if not path or not os.path.isfile(path):
            return ""
        self.statusChanged.emit(Status.VERIFYING.value)
        self.progressChanged.emit(99.0, "—", "—")
        existing = read_completion(path)
        if existing is not None:
            ok, reason = verify_completion(path, full_hash=True)
            if ok:
                return path
            if reason in ("hash_mismatch", "size_mismatch"):
                invalid = path + ".hash-mismatch"
                try:
                    atomic_replace(path, invalid)
                except OSError:
                    invalid = path
                log.error(
                    "hash/tamanho do download não confere (%s); preservado em %s",
                    reason, invalid,
                )
                return ""
        probe = probe_media(path)
        videos, audios, _subs, duration = analyze(probe or {})
        if not videos and not audios:
            invalid = path + ".invalid"
            try:
                os.replace(path, invalid)
            except OSError:
                invalid = path
            log.warning("download inválido preservado em %s", invalid)
            return ""
        identity = self._source_identity(media_url)
        try:
            record = build_completion(
                path,
                source_key=str(identity.get("key") or ""),
                # Never persist signed query tokens in a sidecar next to media.
                source_url=str(identity.get("canonical_url") or ""),
                settings={
                    "format_mode": self.format_mode,
                    "quality": self.quality,
                    "container": self.container,
                    "codec": self.codec,
                },
                extra={"identity": identity, "duration": duration, "kind": "download"},
            )
            write_completion(path, record)
            if self.catalog_path:
                Catalog(self.catalog_path).register(record, kind="download")
        except Exception:
            log.exception("não foi possível gravar o sidecar de %s", path)
        return path

    def _ytdlp_argv(self, engine_key: str | None = None) -> list[str] | None:
        """Escolhe como executar o yt-dlp.

        Em ambiente de desenvolvimento prefere o módulo ``yt_dlp`` (atualizável
        via pip). Em build empacotado, ``sys.executable`` é o próprio app (não é
        Python), então usamos sempre o binário autônomo baixado no PATH.
        O motor ``yt-dlp-nightly`` tenta primeiro um binário com esse nome.
        """
        key = get_engine(engine_key or self.engine).key
        if key == "yt-dlp-nightly":
            nightly = find_tool_binary(("yt-dlp-nightly",))
            if nightly:
                return [nightly]
        if not config.is_frozen():
            try:
                import yt_dlp  # noqa: F401

                return [sys.executable, "-m", "yt_dlp"]
            except ImportError:
                pass
        binary = which("yt-dlp")
        return [binary] if binary else None

    def _run_ytdlp(
        self,
        target: str,
        referer: str | None = None,
        engine_key: str | None = None,
    ) -> tuple[bool, str]:
        """Executa yt-dlp em subprocesso e repassa o progresso pela GUI."""
        try:
            validate_http_url(target)
        except UrlPolicyError as exc:
            return False, self._t("err_invalid_url", reason=exc.reason)
        key = get_engine(engine_key or self.engine).key
        if engine_key is None or key == get_engine(self.engine).key:
            # Chamada sem argumento preserva monkeypatches de ``_ytdlp_argv``.
            base_argv = self._ytdlp_argv()
        else:
            base_argv = self._ytdlp_argv(key)
        if not base_argv:
            return False, self._t("err_ytdlp_missing")

        extra_downloader = ""
        if key == "yt-dlp-aria2c":
            extra_downloader = "aria2c"
        elif key == "yt-dlp-ffmpeg":
            extra_downloader = "ffmpeg"
        if extra_downloader:
            spec = get_engine(key)
            if not find_tool_binary(spec.bins):
                tool = spec.bins[0] if spec.bins else extra_downloader
                return False, self._t("err_engine_tool_missing", tool=tool)

        os.makedirs(self.outdir, exist_ok=True)
        # Nome curto/estável (hash) ou título da própria página/metadados.
        name_base, out_template = self._output_template(target)

        cmd = base_argv + [
            "--newline",
            "--progress",
            "--no-playlist",
            "--no-mtime",
            "--no-overwrites",
            "--windows-filenames",
            "--retries",
            "3",
            "--fragment-retries",
            "5",
            "--socket-timeout",
            "20",
            "--concurrent-fragments",
            str(self.fragments),
        ]
        if extra_downloader:
            cmd += ["--downloader", extra_downloader]
        cmd += self._format_args()
        cmd += [
            # Título real da página/metadados; usado só para exibição,
            # independentemente do modo de nome do arquivo.
            "--print",
            f"before_dl:{TITLE_PREFIX}%(title)s",
            "--print",
            "after_move:filepath",
            "-o",
            out_template,
            "--user-agent",
            USER_AGENT,
        ]
        if self.limit_rate:
            cmd += ["--limit-rate", self.limit_rate]
        if referer:
            # Cinto e suspensórios: mesmo que um chamador futuro passe a URL
            # original, query/fragmento/credenciais nunca chegam ao yt-dlp.
            referer = sanitize_referer(referer)
            if referer:
                cmd += ["--add-header", f"Referer:{referer}"]
        cookie_args = self._build_cookies_args()
        if cookie_args:
            log.info("cookies ativos: %s", " ".join(cookie_args))
            cmd += cookie_args
        cmd.append(target)

        # Nunca reativar --compat-options allow-unsafe-ext: o yt-dlp desativa
        # essa proteção por um motivo (CVE-2024-38519) e a validação posterior
        # não desfaz eventual processamento perigoso do extrator. URLs com
        # extensão incomum devem ser tratadas por um fluxo direto de mídia,
        # não por um retry inseguro.
        return self._run_process(cmd)

    def _build_cookies_args(self) -> list[str]:
        """Converte a configuração de cookies em argumentos do yt-dlp.

        ``"browser:<nome>"`` -> ``--cookies-from-browser``;
        ``"file:<caminho>"`` -> ``--cookies``; ``""`` -> sem cookies.
        """
        if not self.cookies:
            return []
        if self.cookies.startswith("browser:"):
            name = self.cookies[len("browser:"):].strip().lower()
            if name:
                return ["--cookies-from-browser", name]
        elif self.cookies.startswith("file:"):
            path = self.cookies[len("file:"):].strip()
            if path and os.path.isfile(path):
                return ["--cookies", path]
            log.warning("arquivo de cookies não encontrado: %r", path)
        return []

    # ---------------------------------------------------- download via ffmpeg
    def _ffmpeg_cookie_header(self, media_url: str) -> str:
        """Convert Netscape ``cookies.txt`` to an ffmpeg Cookie header.

        Cookies are scoped by domain/path/secure/expiry.  Sending every line
        (the previous behavior) leaked cookies for unrelated sites to the media
        host and dropped ``#HttpOnly_`` cookies -- exactly the ones used by
        authenticated HLS.  Windows CRLF is stripped as well.
        """
        if not self.cookies.startswith("file:"):
            return ""
        path = self.cookies[len("file:"):].strip()
        if not path or not os.path.isfile(path):
            return ""
        try:
            target = urlsplit(media_url)
        except ValueError:
            return ""
        host = (target.hostname or "").lower()
        request_path = target.path or "/"
        secure_request = target.scheme.lower() == "https"
        now = time.time()
        pairs: list[str] = []
        try:
            with open(path, encoding="utf-8", errors="ignore") as handle:
                for raw in handle:
                    line = raw.rstrip("\r\n")
                    if not line.strip():
                        continue
                    http_only = line.startswith("#HttpOnly_")
                    if line.startswith("#") and not http_only:
                        continue
                    if http_only:
                        line = line[len("#HttpOnly_"):]
                    parts = line.split("\t")
                    if len(parts) < 7:
                        continue
                    domain, include_sub, cookie_path, secure, expires, name, value = parts[:7]
                    domain = domain.strip().lower().lstrip(".")
                    if not domain or not name:
                        continue
                    if not (
                        host == domain
                        or (include_sub.strip().upper() == "TRUE" and host.endswith("." + domain))
                    ):
                        continue
                    cookie_path = cookie_path or "/"
                    if cookie_path != "/":
                        prefix = cookie_path.rstrip("/") + "/"
                        if not (
                            request_path == cookie_path.rstrip("/")
                            or request_path.startswith(prefix)
                        ):
                            continue
                    if secure.strip().upper() == "TRUE" and not secure_request:
                        continue
                    try:
                        expiry = float(expires or 0)
                    except ValueError:
                        expiry = 0.0
                    if expiry and expiry < now:
                        continue
                    pairs.append(f"{name.strip()}={value.strip()}")
        except OSError:
            return ""
        return "; ".join(pairs)

    def _install_ffmpeg_output(self, temp: str, out_path: str,
                               media_url: str) -> str:
        """Validate temp, atomically install it and write the sidecar."""
        if not temp or not os.path.isfile(temp) or os.path.getsize(temp) <= 0:
            self._safe_remove(temp)
            return ""
        probe = probe_media(temp)
        videos, audios, _subs, _duration = analyze(probe or {})
        if not videos and not audios:
            self._safe_remove(temp)
            return ""
        try:
            atomic_replace(temp, out_path)
        except OSError:
            self._safe_remove(temp)
            return ""
        # Sidecar/hash are written once by ``_succeed`` after the fallback
        # returns; do not hash the same large file twice here.
        return out_path

    def _run_ffmpeg(self, media_url: str) -> tuple[bool, str]:
        """Fallback final via ffmpeg, respeitando modo/contêiner/referer."""
        try:
            validate_http_url(media_url)
        except UrlPolicyError as exc:
            return False, self._t("err_invalid_url", reason=exc.reason)
        ffmpeg = which("ffmpeg")
        if not ffmpeg:
            return False, self._t("err_ffmpeg_missing")

        digest = url_digest(media_url)
        audio_only = self.format_mode == "audio_only"
        if audio_only:
            container = (
                self.container if self.container in AUDIO_CONTAINERS
                else DEFAULT_AUDIO_CONTAINER
            )
        else:
            container = self.container or DEFAULT_VIDEO_CONTAINER
            if container not in ("mp4", "mkv", "webm", "mov", "avi"):
                container = "mp4"
        prefix = "vid" if self.naming_mode == "id" else "hls"
        out_path = os.path.join(self.outdir, f"{prefix}_{digest}.{container}")
        if os.path.exists(out_path) and read_completion(out_path) is not None:
            # Reuse only a file with a sidecar whose hash still matches.  A
            # legacy/partial file is left in place and replaced atomically only
            # after the new fallback output validates.
            ok, _reason = verify_completion(out_path, full_hash=True)
            if ok:
                return True, out_path

        duration = probe_duration(media_url)
        http_args = ["-user_agent", USER_AGENT]
        referer = referer_for(media_url, self.url)
        if referer:
            http_args += ["-referer", referer]
        cookie_header = self._ffmpeg_cookie_header(media_url)
        if cookie_header:
            http_args += ["-cookies", cookie_header]

        temp = out_path + f".part.{uuid.uuid4().hex[:10]}.{container}"
        last_error = "desconhecido"
        if audio_only:
            codec = {
                "mp3": "libmp3lame", "m4a": "aac", "wav": "pcm_s16le",
                "flac": "flac", "opus": "libopus",
            }.get(container, "aac")
            cmd = (
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "info"]
                + http_args
                + ["-i", media_url, "-vn", "-c:a", codec, temp]
            )
            ok, last_error = self._run_process(
                cmd, duration=duration, is_ffmpeg=True
            )
            if not ok:
                self._safe_remove(temp)
                return False, last_error
            finalized = self._install_ffmpeg_output(temp, out_path, media_url)
            return (True, finalized) if finalized else (False, last_error)

        # Copiar direto; recodificar áudio; recodificar tudo. Em "apenas
        # vídeo" todas as receitas usam -an.
        video_codec = "libvpx-vp9" if container == "webm" else "libx264"
        if container == "webm":
            audio_codec = "libopus"
        elif container == "avi":
            # AAC in AVI is poorly supported by players; MP3 is the safe path.
            audio_codec = "libmp3lame"
        else:
            audio_codec = "aac"
        if self.format_mode == "video_only":
            recipes = [
                ["-c", "copy", "-an"],
                ["-c:v", "copy", "-an"],
                ["-c:v", video_codec, "-preset", "veryfast", "-an"],
            ]
        else:
            bsf = ["-bsf:a", "aac_adtstoasc"] if container in ("mp4", "mov") else []
            recipes = [
                ["-c", "copy"] + bsf,
                ["-c:v", "copy", "-c:a", audio_codec] + bsf,
                ["-c:v", video_codec, "-preset", "veryfast", "-c:a", audio_codec],
            ]
        for recipe in recipes:
            if self._cancel:
                self._safe_remove(temp)
                return False, self._t("err_cancelled")
            cmd = (
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "info"]
                + http_args
                + ["-i", media_url]
                + recipe
                + [temp]
            )
            ok, last_error = self._run_process(cmd, duration=duration, is_ffmpeg=True)
            if ok:
                finalized = self._install_ffmpeg_output(temp, out_path, media_url)
                if finalized:
                    return True, finalized
            if self._cancel:
                self._safe_remove(temp)
                return False, self._t("err_cancelled")
            self._safe_remove(temp)
        return False, last_error

    # ----------------------------------------------------- executor genérico
    def _run_process(
        self,
        cmd: list[str],
        duration: float | None = None,
        is_ffmpeg: bool = False,
        generic: bool = False,
    ) -> tuple[bool, str]:
        """Roda um subprocesso, parseia o progresso e retorna (ok, mensagem).

        ``generic=True`` é usado por motores externos (gallery-dl, you-get,
        aria2c, wget, custom): drena stdout/stderr em paralelo, mostra
        progresso quando houver percentual e considera sucesso apenas o
        código de saída zero.
        """
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **spawn_kwargs(),
        )

        stderr_lines: deque[str] = deque(maxlen=400)
        stdout_lines: deque[str] = deque(maxlen=200)
        line_queue: queue.Queue[str] = queue.Queue()

        def _drain_stderr() -> None:
            for raw in self._proc.stderr:
                line = raw.rstrip("\n")
                stderr_lines.append(line)
                line_queue.put(line)

        def _drain_generic_stdout() -> None:
            for raw in self._proc.stdout:
                line = raw.rstrip("\n")
                stdout_lines.append(line)
                match = GENERIC_PROGRESS_RE.search(line)
                if match:
                    try:
                        pct = min(99.0, float(match.group(1).replace(",", ".")))
                    except ValueError:
                        pct = -1.0
                    if pct >= 0:
                        self.statusChanged.emit(Status.DOWNLOADING.value)
                        self.progressChanged.emit(pct, "—", "—")
                if self._cancel:
                    proc = self._proc
                    if proc is not None:
                        terminate_tree(proc)
                    break

        drainer = threading.Thread(target=_drain_stderr, daemon=True)
        drainer.start()
        stdout_drainer: threading.Thread | None = None
        if generic:
            stdout_drainer = threading.Thread(
                target=_drain_generic_stdout, daemon=True
            )
            stdout_drainer.start()

        result_msg = ""
        try:
            if generic:
                proc = self._proc
                while proc.poll() is None:
                    if self._cancel:
                        terminate_tree(proc)
                        break
                    time.sleep(0.1)
            elif is_ffmpeg:
                self._consume_ffmpeg_stderr(line_queue, duration)
            else:
                result_msg = self._consume_ytdlp_stdout(self._proc)
        finally:
            rc = self._wait_or_kill(self._proc, timeout=10)
            drainer.join(timeout=2)
            if stdout_drainer is not None:
                stdout_drainer.join(timeout=2)
            self._proc = None

        if self._cancel:
            if is_ffmpeg:
                self._safe_remove(cmd[-1])
            elif not generic:
                self._cleanup_temp_files(result_msg)
            return False, self._t("err_cancelled")

        if rc != 0:
            if stderr_lines:
                log.error("rc=%s | stderr:\n%s", rc, "\n".join(list(stderr_lines)[-15:]))
            else:
                tail = "\n".join(list(stdout_lines)[-15:]) if generic else result_msg[-500:]
                log.error("rc=%s | stdout final: %r", rc, tail)
            if is_ffmpeg:
                self._safe_remove(cmd[-1])
            elif not generic:
                self._cleanup_temp_files(result_msg)
            if stderr_lines:
                errors = [
                    line for line in stderr_lines
                    if "error" in line.lower() or "ERROR" in line
                ]
                msg = errors[-1] if errors else stderr_lines[-1]
                return False, msg.strip()
            if generic and stdout_lines:
                return False, stdout_lines[-1].strip()
            return False, result_msg or self._t("err_process_code", code=rc)

        if generic:
            return True, ""
        if is_ffmpeg:
            if os.path.exists(cmd[-1]):
                return True, cmd[-1]
            log.warning("ffmpeg rc=0 sem arquivo; stderr:\n%s", "\n".join(list(stderr_lines)[-12:]))
            return False, self._t("err_ffmpeg_no_output")
        if result_msg:
            real = resolve_existing_file(result_msg)
            if real:
                if real != result_msg:
                    log.warning("caminho impresso != arquivo real; resolvido: %r", real)
                if self.naming_mode != "title":
                    real = shorten_name(real)
                return True, real
        log.warning(
            "yt-dlp rc=0 sem arquivo detectado; stdout:\n%s",
            "\n".join(self._stdout_tail[-12:]) or "(vazio)",
        )
        return False, result_msg or self._t("err_ytdlp_no_output")

    @staticmethod
    def _wait_or_kill(proc: subprocess.Popen, timeout: float = 10.0) -> int:
        """Espera o processo, mas nunca fica bloqueado para sempre.

        ``terminate_tree`` pode falhar (taskkill sem permissão, processo
        zumbi, etc.). Nesse caso tentamos ``kill`` e, se ainda assim o
        processo não morrer, retornamos -1 para o worker conseguir sair.
        """
        try:
            return proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            terminate_tree(proc)
        try:
            return proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                return proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                log.error("processo %s não terminou após kill", proc.pid)
                return -1

    @staticmethod
    def _safe_remove(path: str) -> None:
        try:
            os.remove(path)
        except OSError:
            pass

    def _looks_like_non_video(self, path: str) -> bool:
        """Valida conteúdo baixado antes de publicá-lo como mídia.

        Além de HTML/playlist, exige um contêiner conhecido ou um probe com
        vídeo/áudio real. Mantido como defesa em profundidade; não existe mais
        retry com ``allow-unsafe-ext``.
        """
        try:
            with open(path, "rb") as fh:
                head = fh.read(4096)
        except OSError:
            return True
        lower = head.lower()
        if (
            b"<html" in lower
            or b"<!doctype" in lower
            or b"<head" in lower
            or b"<body" in lower
            or lower.lstrip().startswith(b"#extm3u")
        ):
            return True
        probe = probe_media(path)
        if probe:
            videos, audios, _subs, _duration = analyze(probe)
            if not videos and not audios:
                return True
            return False
        return not self._looks_like_known_container(head)

    @staticmethod
    def _looks_like_known_container(head: bytes) -> bool:
        if len(head) >= 12 and head[4:8] == b"ftyp":
            return True
        if head.startswith(b"\x1aE\xdf\xa3"):  # Matroska/WebM
            return True
        if head.startswith(b"RIFF") and head[8:12] in (b"AVI ", b"WAVE"):
            return True
        if head.startswith(b"OggS") or head.startswith(b"fLaC"):
            return True
        if head.startswith(b"ID3") or (len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
            return True
        if head[:1] == b"\x47":  # MPEG-TS
            return True
        return False

    def _cleanup_temp_files(self, out_path: str) -> None:
        """Remove arquivos temporários (.part / .ytdl) de downloads cancelados."""
        if not out_path:
            return
        for pattern in (out_path + ".part", out_path + ".ytdl", out_path + ".part-Frag*"):
            try:
                for f in glob.glob(pattern):
                    os.remove(f)
            except OSError:
                pass

    def _consume_ytdlp_stdout(self, proc) -> str:
        """Lê o stdout do yt-dlp e emite sinais de progresso."""
        out_path: str | None = None
        for line in proc.stdout:
            if self._cancel:
                terminate_tree(proc)
                break
            line = line.strip()
            if not line:
                continue
            self._stdout_tail.append(line)
            if len(self._stdout_tail) > 40:
                self._stdout_tail.pop(0)
            if line.startswith(TITLE_PREFIX):
                title = line[len(TITLE_PREFIX):].strip()
                if title:
                    self._metadata_title = True
                    self.titleChanged.emit(title)
                continue
            m = PROGRESS_RE.search(line)
            if m:
                pct = min(100.0, float(m.group(1)))
                size = m.group(2)
                speed = m.group(3) or "—"
                self.statusChanged.emit(Status.DOWNLOADING.value)
                self.progressChanged.emit(pct, speed, size)
                continue
            if os.path.isabs(line):
                out_path = line.strip()
                if not self._metadata_title:
                    self.titleChanged.emit(os.path.basename(out_path))
                continue
            dm = re.search(r"\[download\] Destination: (.+)", line)
            if dm:
                out_path = dm.group(1).strip()
                if not self._metadata_title:
                    self.titleChanged.emit(os.path.basename(out_path))
                continue
            skip = re.search(r"\[download\] (.+?) has already been downloaded", line)
            if skip:
                out_path = skip.group(1).strip()
                continue
            mm = re.search(r"\[(?:Merger|VideoMerge|Mux)\]\s*Merging formats into \"(.+)\"", line)
            if mm:
                out_path = mm.group(1).strip()
                self.titleChanged.emit(os.path.basename(out_path))
        return out_path or ""

    def _consume_ffmpeg_stderr(self, line_queue: queue.Queue[str], duration) -> None:
        """Consome o stderr do ffmpeg por fila (sem busy-wait).

        Detecta travamento: se nenhuma linha nova chega por
        ``FFMPEG_STALL_TIMEOUT`` segundos com o processo vivo, encerra.
        """
        self.statusChanged.emit(Status.DOWNLOADING.value)
        last_time = 0.0
        last_activity = time.time()
        while True:
            if self._cancel:
                proc = self._proc
                if proc is not None:
                    terminate_tree(proc)
                break
            try:
                line = line_queue.get(timeout=0.25)
                last_activity = time.time()
            except queue.Empty:
                proc = self._proc
                if proc is None or proc.poll() is not None:
                    break
                if time.time() - last_activity > FFMPEG_STALL_TIMEOUT:
                    log.warning("ffmpeg sem progresso por %.0fs — encerrando", FFMPEG_STALL_TIMEOUT)
                    terminate_tree(proc)
                    break
                continue
            tm = FFMPEG_TIME_RE.search(line)
            if not tm:
                continue
            h, m_, s = tm.groups()
            t = int(h) * 3600 + int(m_) * 60 + float(s)
            if t >= last_time:
                last_time = t
            pct = (last_time / duration * 100.0) if duration else 0.0
            sm = FFMPEG_SIZE_RE.search(line)
            speed = FFMPEG_SPEED_RE.search(line)
            self.progressChanged.emit(
                min(99.0, pct),
                speed.group(1) if speed else "—",
                sm.group(1) if sm else "—",
            )

    # -------------------------------------------------- conclusão e miniatura
    def _maybe_compress(self, path: str) -> str | None:
        """Reencoda para H.264/H.265 usando o mesmo planejador da aba Compressão.

        Retorna o caminho final (original ou comprimido) ou ``None`` se o
        usuário cancelou durante a compressão. Em falha/validação inválida,
        mantém o original; nunca reaproveita um arquivo parcial existente.
        """
        if self.codec not in ("h264", "h265") or self.format_mode == "audio_only":
            return path
        if not path or not os.path.isfile(path):
            return path
        if self._cancel:
            return None
        if not which("ffmpeg"):
            return path

        codec = "h264" if self.codec == "h264" else "hevc"
        container = self.container if self.container in ("mp4", "mkv", "mov", "avi") else "mkv"
        if codec == "hevc" and container == "avi":
            container = "mkv"  # HEVC em AVI é mal suportado
        source_probe = probe_media(path)
        if not source_probe:
            log.warning("compressão ignorada: ffprobe não conseguiu ler %s", path)
            return path
        settings = CompressionSettings(
            codec=codec,
            container=container,
            quality=CRF.get(self.codec, {}).get(self.compress_level, 23),
            speed="balanced",
            only_if_smaller=True,
            replace_original=False,
            reencode_hevc=True,
            skip_hdr=True,
            deinterlace="auto",
            denoise="off",
            audio_mode="auto",
            subtitle_mode="all",
        )
        reason = skip_reason(settings, source_probe)
        if reason:
            log.info("compressão ignorada (%s): %s", reason, path)
            return path

        guard = FileGuard.capture(path)
        final = reserve_output_path(
            path, codec, container,
            suffix="h265" if codec == "hevc" else "h264",
        )
        tmp = f"{final}.part.{uuid.uuid4().hex[:10]}.{container}"
        encoder = "libx264" if codec == "h264" else "libx265"
        # Sem -progress pipe:1 aqui: _run_process() lê o progresso do stderr
        # do ffmpeg, como faz no fallback de download.
        cmd = build_args(
            path, tmp, settings, encoder, source_probe,
            progress_pipe=False, log_level="info",
        )
        duration = analyze(source_probe)[3] or probe_duration(path)
        self.statusChanged.emit(Status.ENCODING.value)
        try:
            ok, err = self._run_process(cmd, duration=duration, is_ffmpeg=True)
            if self._cancel:
                self._safe_remove(tmp)
                return None
            if not ok:
                log.warning("compressão falhou (%s) — mantendo original", err)
                self._safe_remove(tmp)
                return path

            out_probe = probe_media(tmp)
            invalid = validate_output_quality(
                source_probe, out_probe, tmp, settings, duration,
                encoder="libx265" if codec == "hevc" else "libx264",
            )
            if invalid:
                log.warning("compressão inválida (%s) — mantendo original", invalid)
                self._safe_remove(tmp)
                return path
            visual = validate_visual_quality(path, tmp, settings, source_probe)
            if visual:
                log.warning("qualidade visual insuficiente (%s) — mantendo original", visual)
                self._safe_remove(tmp)
                return path
            # A compressão durante o download nunca deve piorar o tamanho.
            if os.path.getsize(tmp) >= os.path.getsize(path):
                log.info("compressão não reduziu o tamanho — mantendo original")
                self._safe_remove(tmp)
                return path
            unchanged, reason = guard.unchanged()
            if not unchanged:
                log.warning("original mudou durante a compressão (%s) — mantendo", reason)
                self._safe_remove(tmp)
                return path
            expected_hash = sha256_file(tmp)
            try:
                atomic_replace(tmp, final)
            except OSError as exc:
                log.warning("não foi possível finalizar a compressão: %s", exc)
                self._safe_remove(tmp)
                return path
            if sha256_file(final).lower() != expected_hash.lower():
                log.error("hash do arquivo final não confere — removendo saída")
                self._safe_remove(final)
                return path
            finalized = self._finalize_download(final, media_url=self.url)
            if not finalized:
                return path
            log.info(
                "comprimido (%s/%s): %s -> %s (original mantido)",
                self.codec, self.compress_level, path, final,
            )
            return final
        finally:
            release_output_path(final)

    def _succeed(self, path: str) -> None:
        validated = self._finalize_download(path)
        if not validated:
            self.failed.emit(
                self.url,
                self._t("err_invalid_download", path=path),
            )
            self.finished.emit()
            return
        path = validated
        compressed = self._maybe_compress(path)
        if compressed is None:  # cancelado durante a compressão
            self.cancelled.emit(self.url)
            self.finished.emit()
            return
        path = compressed
        try:
            thumb = extract_thumbnail(path)
        except Exception:
            thumb = None
        if thumb:
            self.thumbnailReady.emit(thumb)
        self.succeeded.emit(self.url, path)
        self.finished.emit()

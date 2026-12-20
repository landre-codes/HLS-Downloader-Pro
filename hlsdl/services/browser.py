"""Fallback final de descoberta: renderiza a página no navegador do sistema.

Usado somente quando todas as tentativas anteriores falharam (motor escolhido,
yt-dlp padrão e raspagem estática com ``requests`` + ``BeautifulSoup``). O
objetivo é páginas cujo player só monta a mídia via JavaScript.

Princípios:

* **Sem navegador embutido**: usa um Chrome/Edge/Brave/Chromium já instalado
  pelo usuário (no Windows tenta primeiro o navegador padrão do sistema);
* **Driver opcional**: Playwright (Python) ou Puppeteer (Node) já presentes no
  ambiente; se nenhum existir, o fallback é silenciosamente ignorado;
* **Perfis limpos**: abre um contexto novo (sem o perfil/cookies do usuário),
  em modo headless, com tempo e quantidade de URLs limitados;
* **Mesma política de rede do scraper**: só HTTP/HTTPS, candidatos validados e
  páginas públicas não podem apontar para loopback/rede local.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys

from ..netpolicy import (
    UrlPolicyError,
    validate_http_url,
)
from ..services.procutils import (
    popen_kwargs,
    spawn_kwargs,
    terminate_tree,
)
from .scraper import (
    ScrapedMedia,
    accept_media_candidate,
    classify_media_url,
)

log = logging.getLogger("hlsdl")

_KIND_RANK = {"hls": 0, "dash": 1, "video": 2, "audio": 3}
_MAX_URLS = 256
_MAX_DOM_URLS = 128
_MAX_PROBE_BYTES = 2 * 1024 * 1024
_PROBE_TIMEOUT_MIN = 5.0
_PROBE_TIMEOUT_MAX = 60.0
_WAIT_MS_MIN = 500
_WAIT_MS_MAX = 6000

_BAD_SCHEMES = (
    "data:", "blob:", "javascript:", "file:", "about:", "chrome:",
    "chrome-extension:", "edge:", "devtools:", "view-source:",
)

_DOM_PROBE_JS = """
() => {
  const dom = [];
  document.querySelectorAll('video, source, audio').forEach((el) => {
    for (const attr of ['currentSrc', 'src']) {
      try { if (el[attr]) dom.push(el[attr]); } catch (e) {}
    }
    for (const attr of ['data-src', 'data-url', 'data-video', 'data-file',
                        'data-hls', 'data-mp4', 'data-stream']) {
      try {
        const value = el.getAttribute(attr);
        if (value) dom.push(value);
      } catch (e) {}
    }
  });
  const resources = [];
  try {
    performance.getEntriesByType('resource').forEach((entry) => {
      if (entry && entry.name) resources.push(entry.name);
    });
  } catch (e) {}
  let poster = '';
  const video = document.querySelector('video');
  if (video && video.poster) poster = video.poster;
  const og = document.querySelector('meta[property="og:image"]');
  if (!poster && og && og.content) poster = og.content;
  return {
    href: location.href,
    title: document.title || '',
    poster: poster || '',
    dom: dom.slice(0, 128),
    resources: resources.slice(0, 128),
  };
}
"""

_PUPPETEER_RESOLVE_JS = (
    "try{require.resolve('puppeteer-core');console.log('puppeteer-core')}"
    "catch(e){try{require.resolve('puppeteer');console.log('puppeteer')}"
    "catch(e2){process.exit(1)}}"
)

_PUPPETEER_PROBE_JS = r"""
const [url, exe, waitMs, timeoutMs, ua] = process.argv.slice(1);
let puppeteer;
try { puppeteer = require('puppeteer-core'); }
catch (e) { puppeteer = require('puppeteer'); }
(async () => {
  const browser = await puppeteer.launch({
    executablePath: exe,
    headless: true,
    args: ['--autoplay-policy=no-user-gesture-required', '--mute-audio'],
  });
  try {
    const page = await browser.newPage();
    if (ua) await page.setUserAgent(ua);
    await page.setViewport({ width: 1280, height: 720 });
    const urls = [];
    page.on('request', (req) => {
      if (urls.length < 256) {
        try { urls.push(req.url()); } catch (e) {}
      }
    });
    await page.goto(url, { waitUntil: 'domcontentloaded', timeout: Number(timeoutMs) });
    await new Promise((resolve) => setTimeout(resolve, Number(waitMs)));
    const info = await page.evaluate(() => {
      const dom = [];
      document.querySelectorAll('video, source, audio').forEach((el) => {
        for (const attr of ['currentSrc', 'src']) {
          try { if (el[attr]) dom.push(el[attr]); } catch (e) {}
        }
        for (const attr of ['data-src', 'data-url', 'data-video', 'data-file',
                            'data-hls', 'data-mp4', 'data-stream']) {
          try {
            const value = el.getAttribute(attr);
            if (value) dom.push(value);
          } catch (e) {}
        }
      });
      const resources = [];
      try {
        performance.getEntriesByType('resource').forEach((entry) => {
          if (entry && entry.name) resources.push(entry.name);
        });
      } catch (e) {}
      let poster = '';
      const video = document.querySelector('video');
      if (video && video.poster) poster = video.poster;
      const og = document.querySelector('meta[property="og:image"]');
      if (!poster && og && og.content) poster = og.content;
      return {
        href: location.href,
        title: document.title || '',
        poster: poster || '',
        dom: dom.slice(0, 128),
        resources: resources.slice(0, 128),
      };
    });
    process.stdout.write(JSON.stringify({
      href: info.href,
      title: String(info.title || '').slice(0, 200),
      poster: info.poster || '',
      dom: info.dom || [],
      urls: urls.concat(info.resources || []).slice(0, 256),
    }));
  } finally {
    try { await browser.close(); } catch (e) {}
  }
})().catch((err) => {
  console.error(String((err && err.stack) || err));
  process.exit(1);
});
"""


# ----------------------------------------------------------- navegador do SO
def _existing_file(path: str) -> str:
    return path if path and os.path.isfile(path) else ""


def _windows_browser_candidates() -> list[str]:
    roots = [
        os.environ.get("PROGRAMFILES", ""),
        os.environ.get("PROGRAMFILES(X86)", ""),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    relative = {
        "chrome": (r"Google\Chrome\Application\chrome.exe",),
        "msedge": (r"Microsoft\Edge\Application\msedge.exe",),
        "brave": (r"BraveSoftware\Brave-Browser\Application\brave.exe",),
        "chromium": (r"Chromium\Application\chrome.exe",),
        "vivaldi": (r"Vivaldi\Application\vivaldi.exe",),
        "opera": (r"Programs\Opera\opera.exe",),
    }
    keys = _windows_browser_preference()
    ordered = keys + [k for k in relative if k not in keys]
    paths: list[str] = []
    for key in ordered:
        for rel in relative.get(key, ()):
            for root in roots:
                if root:
                    paths.append(os.path.join(root, rel))
    # App Paths registrados por instaladores (Chrome/Edge costumam estar lá).
    app_paths = {
        "chrome": "chrome.exe",
        "msedge": "msedge.exe",
        "brave": "brave.exe",
        "vivaldi": "vivaldi.exe",
        "opera": "opera.exe",
    }
    for key in ordered:
        exe = app_paths.get(key)
        if not exe:
            continue
        for hive in ("HKLM", "HKCU"):
            try:
                import winreg

                subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
                root = winreg.HKEY_LOCAL_MACHINE if hive == "HKLM" else winreg.HKEY_CURRENT_USER
                with winreg.OpenKey(root, subkey) as handle:
                    value, _kind = winreg.QueryValueEx(handle, "")
                    if isinstance(value, str) and value:
                        paths.append(value.strip('"'))
            except Exception:
                continue
    return paths


def _windows_browser_preference() -> list[str]:
    """Navegador padrão do usuário no Windows, se for baseado em Chromium."""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\Shell\Associations"
            r"\UrlAssociations\http\UserChoice",
        ) as handle:
            prog_id, _kind = winreg.QueryValueEx(handle, "ProgId")
    except Exception:
        return []
    prog = str(prog_id or "").lower()
    if "chrome" in prog:
        return ["chrome"]
    if "edge" in prog:
        return ["msedge"]
    if "brave" in prog:
        return ["brave"]
    if "chromium" in prog:
        return ["chromium"]
    if "vivaldi" in prog:
        return ["vivaldi"]
    if "opera" in prog:
        return ["opera"]
    return []


def _browser_candidates() -> list[str]:
    paths: list[str] = []
    if os.name == "nt":
        paths.extend(_windows_browser_candidates())
    elif sys.platform == "darwin":
        base = "/Applications"
        paths.extend([
            os.path.join(base, "Google Chrome.app/Contents/MacOS/Google Chrome"),
            os.path.join(base, "Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            os.path.join(base, "Brave Browser.app/Contents/MacOS/Brave Browser"),
            os.path.join(base, "Chromium.app/Contents/MacOS/Chromium"),
            os.path.join(base, "Vivaldi.app/Contents/MacOS/Vivaldi"),
        ])
    else:
        for name in (
            "google-chrome-stable", "google-chrome", "chromium", "chromium-browser",
            "microsoft-edge", "microsoft-edge-stable", "brave-browser",
            "vivaldi-stable", "vivaldi",
        ):
            found = shutil.which(name)
            if found:
                paths.append(found)
    return paths


def find_system_browser() -> str:
    """Executável de um navegador Chromium já instalado (ou string vazia)."""
    for path in _browser_candidates():
        found = _existing_file(path)
        if found:
            return found
    return ""


# --------------------------------------------------------------- drivers
def _playwright_available() -> bool:
    try:
        import importlib.util

        return importlib.util.find_spec("playwright") is not None
    except (ImportError, ValueError):
        return False


def _node_path() -> str:
    return shutil.which("node") or ""


def _puppeteer_available() -> bool:
    node = _node_path()
    if not node:
        return False
    try:
        result = subprocess.run(
            [node, "-e", _PUPPETEER_RESOLVE_JS],
            capture_output=True,
            text=True,
            timeout=8,
            encoding="utf-8",
            errors="replace",
            **popen_kwargs(),
        )
    except Exception:
        return False
    return result.returncode == 0 and "puppeteer" in (result.stdout or "")


def detect_backend() -> str:
    """Retorna ``"playwright"``, ``"puppeteer"`` ou ``""``."""
    if _playwright_available():
        return "playwright"
    if _puppeteer_available():
        return "puppeteer"
    return ""


def browser_fallback_available() -> bool:
    """Informa se há navegador do sistema e driver para o fallback final."""
    return bool(find_system_browser()) and bool(detect_backend())


# ----------------------------------------------------- normalização/ranking
def build_media_from_probe(
    probe: dict,
    page_url: str,
    *,
    allow_private: bool = False,
) -> ScrapedMedia | None:
    """Converte a saída bruta do navegador em ``ScrapedMedia`` ranqueado."""
    if not isinstance(probe, dict):
        return None
    final_page = page_url
    raw_page = str(probe.get("page_url") or "").strip()
    if raw_page:
        accepted_page = accept_media_candidate(
            raw_page, page_url, page_url, allow_private=allow_private
        )
        if accepted_page:
            final_page = accepted_page

    ranked: dict[str, tuple[int, int, int, int]] = {}
    counter = 0

    def add(value: object, source_rank: int) -> None:
        nonlocal counter
        if not isinstance(value, str):
            return
        text = value.strip()
        if not text or text.lower().startswith(_BAD_SCHEMES):
            return
        absolute = accept_media_candidate(
            text, final_page, final_page, allow_private=allow_private
        )
        if not absolute:
            return
        info = classify_media_url(absolute)
        if info is None:
            return
        kind, subtype = info
        counter += 1
        rank = (_KIND_RANK.get(kind, 9), source_rank, subtype, counter)
        existing = ranked.get(absolute)
        if existing is None or rank < existing:
            ranked[absolute] = rank

    for value in probe.get("dom_urls") or []:
        add(value, 0)
    for value in probe.get("urls") or []:
        add(value, 1)
    if not ranked:
        return None
    ordered = sorted(ranked.items(), key=lambda item: item[1])
    candidates = [url for url, _rank in ordered]
    best = candidates[0]
    kind_info = classify_media_url(best)
    kind = kind_info[0] if kind_info else ""
    thumbnail = ""
    raw_thumb = str(probe.get("thumbnail") or "").strip()
    if raw_thumb and not raw_thumb.lower().startswith(_BAD_SCHEMES):
        thumbnail = accept_media_candidate(
            raw_thumb, final_page, final_page, allow_private=allow_private
        )
    title = str(probe.get("title") or "").strip()[:200]
    return ScrapedMedia(
        url=best,
        kind=kind,
        title=title,
        thumbnail=thumbnail,
        candidates=candidates,
        page_url=final_page,
    )


# ------------------------------------------------------------- execução
def _probe_playwright(
    url: str,
    browser_path: str,
    user_agent: str,
    timeout: float,
    wait_ms: int,
) -> dict | None:
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return None
    urls: list[str] = []

    def on_request(request) -> None:
        if len(urls) < _MAX_URLS:
            try:
                urls.append(str(request.url))
            except Exception:
                pass

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=browser_path,
                headless=True,
                args=["--autoplay-policy=no-user-gesture-required", "--mute-audio"],
            )
            try:
                context = browser.new_context(
                    user_agent=user_agent or None,
                    viewport={"width": 1280, "height": 720},
                )
                page = context.new_page()
                page.on("request", on_request)
                page.goto(url, wait_until="domcontentloaded", timeout=int(timeout * 1000))
                page.wait_for_timeout(wait_ms)
                info = page.evaluate(_DOM_PROBE_JS)
                if not isinstance(info, dict):
                    info = {}
                resources = [
                    str(v) for v in (info.get("resources") or [])[:_MAX_DOM_URLS]
                ]
                return {
                    "urls": (urls + resources)[:_MAX_URLS],
                    "dom_urls": [str(v) for v in (info.get("dom") or [])[:_MAX_DOM_URLS]],
                    "page_url": str(info.get("href") or getattr(page, "url", "") or url),
                    "title": str(info.get("title") or "")[:200],
                    "thumbnail": str(info.get("poster") or ""),
                }
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
    except Exception as exc:
        log.info("fallback playwright falhou (%s)", type(exc).__name__)
        return None


def _probe_puppeteer(
    url: str,
    browser_path: str,
    user_agent: str,
    timeout: float,
    wait_ms: int,
) -> dict | None:
    node = _node_path()
    if not node:
        return None
    cmd = [
        node, "-e", _PUPPETEER_PROBE_JS,
        url, browser_path, str(wait_ms), str(int(timeout * 1000)), user_agent or "",
    ]
    proc = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **spawn_kwargs(),
        )
        try:
            stdout, _stderr = proc.communicate(timeout=timeout + 8)
        except subprocess.TimeoutExpired:
            terminate_tree(proc)
            try:
                proc.communicate(timeout=3)
            except Exception:
                pass
            return None
        if proc.returncode != 0 or not stdout or len(stdout) > _MAX_PROBE_BYTES:
            return None
        data = json.loads(stdout)
        if not isinstance(data, dict):
            return None
        return {
            "urls": [str(v) for v in (data.get("urls") or [])[:_MAX_URLS]],
            "dom_urls": [str(v) for v in (data.get("dom") or [])[:_MAX_DOM_URLS]],
            "page_url": str(data.get("href") or url),
            "title": str(data.get("title") or "")[:200],
            "thumbnail": str(data.get("poster") or ""),
        }
    except Exception as exc:
        log.info("fallback puppeteer falhou (%s)", type(exc).__name__)
        if proc is not None and proc.poll() is None:
            terminate_tree(proc)
        return None


def discover_with_browser(
    url: str,
    user_agent: str = "",
    *,
    timeout: float = 20.0,
    wait_ms: int = 2500,
    allow_private: bool = False,
) -> ScrapedMedia | None:
    """Abre ``url`` no navegador do sistema e retorna a mídia encontrada."""
    try:
        validate_http_url(url)
    except UrlPolicyError as exc:
        log.info("navegador: URL rejeitada (%s)", exc.reason)
        return None
    try:
        browser_path = find_system_browser()
    except Exception:
        browser_path = ""
    if not browser_path:
        log.info("fallback de navegador indisponível: nenhum navegador compatível")
        return None
    backend = detect_backend()
    if not backend:
        log.info("fallback de navegador indisponível: playwright/puppeteer ausentes")
        return None
    timeout = max(_PROBE_TIMEOUT_MIN, min(float(timeout), _PROBE_TIMEOUT_MAX))
    wait_ms = max(_WAIT_MS_MIN, min(int(wait_ms), _WAIT_MS_MAX))
    if backend == "playwright":
        probe = _probe_playwright(url, browser_path, user_agent, timeout, wait_ms)
    else:
        probe = _probe_puppeteer(url, browser_path, user_agent, timeout, wait_ms)
    if not probe:
        return None
    media = build_media_from_probe(probe, url, allow_private=allow_private)
    if media:
        log.info(
            "navegador (%s): %d candidato(s), melhor tipo=%s",
            backend, len(media.candidates), media.kind,
        )
    return media


__all__ = [
    "browser_fallback_available",
    "build_media_from_probe",
    "detect_backend",
    "discover_with_browser",
    "find_system_browser",
]

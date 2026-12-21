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
import re
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

from ..netpolicy import (
    UrlPolicyError,
    effective_port,
    is_local_host,
    is_local_url,
    resolves_to_local,
    validate_http_url,
)
from ..services.procutils import (
    spawn_kwargs,
    terminate_tree,
)
from .nodejs import node_env, node_executable, puppeteer_resolve
from .scraper import (
    ScrapedMedia,
    accept_media_candidate,
    classify_media_url,
)

log = logging.getLogger("hlsdl")

_KIND_RANK = {"hls": 0, "dash": 1, "video": 2, "audio": 3}
_MAX_URLS = 256
_MAX_DOM_URLS = 128
_MAX_TYPED = 128
_MAX_URL_LEN = 4096
_MAX_PROBE_BYTES = 2 * 1024 * 1024
_PROBE_TIMEOUT_MIN = 5.0
_PROBE_TIMEOUT_MAX = 60.0
_WAIT_MS_MIN = 500
_WAIT_MS_MAX = 6000

_CONTENT_TYPE_KINDS = {
    "application/vnd.apple.mpegurl": "hls",
    "application/x-mpegurl": "hls",
    "audio/mpegurl": "hls",
    "audio/x-mpegurl": "hls",
    "application/dash+xml": "dash",
    "video/mp4": "video",
    "video/webm": "video",
    "video/quicktime": "video",
    "video/x-matroska": "video",
    "video/mp2t": "video",
    "audio/mpeg": "audio",
    "audio/mp4": "audio",
    "audio/aac": "audio",
    "audio/ogg": "audio",
    "audio/webm": "audio",
    "audio/flac": "audio",
}

# Flags de inicialização: menos serviços de fundo/extensões e nenhum popup
# de primeira execução. Não desativam JavaScript (os players precisam dele).
_BROWSER_ARGS = (
    "--autoplay-policy=no-user-gesture-required",
    "--mute-audio",
    "--disable-extensions",
    "--disable-component-extensions-with-background-pages",
    "--disable-default-apps",
    "--disable-sync",
    "--no-first-run",
    "--disable-background-networking",
    "--disable-features=Translate,OptimizationHints,MediaRouter",
)

# Bloqueio conservador de anúncios/rastreadores/popunders no fallback por
# navegador. URLs de mídia reconhecidas nunca são bloqueadas.
_AD_HOST_SUFFIXES = (
    "doubleclick.net",
    "googlesyndication.com",
    "googleadservices.com",
    "googletagmanager.com",
    "googletagservices.com",
    "google-analytics.com",
    "analytics.google.com",
    "adservice.google.com",
    "2mdn.net",
    "amazon-adsystem.com",
    "adnxs.com",
    "pubmatic.com",
    "rubiconproject.com",
    "openx.net",
    "casalemedia.com",
    "criteo.com",
    "taboola.com",
    "outbrain.com",
    "revcontent.com",
    "mgid.com",
    "popads.net",
    "popcash.net",
    "propellerads.com",
    "adsterra.com",
    "exoclick.com",
    "exosrv.com",
    "juicyads.com",
    "trafficjunky.net",
    "hilltopads.net",
    "adcash.com",
    "bidvertiser.com",
    "clickadu.com",
    "onclckds.com",
    "scorecardresearch.com",
    "quantserve.com",
    "hotjar.com",
    "clarity.ms",
    "mc.yandex.ru",
    "adsrvr.org",
    "adform.net",
    "smartadserver.com",
    "yieldmo.com",
    "media.net",
    "contextweb.com",
    "sharethrough.com",
    "teads.tv",
    "spotxchange.com",
    "springserve.com",
    "innovid.com",
    "moatads.com",
    "adsafeprotected.com",
)
_AD_PATH_RE = re.compile(
    r"(?:^|[/_.-])(?:ads?|adserver|advert|advertisement|popunder|prebid|"
    r"pagead|gampad|ad_banner|banner_ad|sponsored)(?:[/_.-]|$)",
    re.IGNORECASE,
)
_LIGHT_BLOCK_TYPES = ("image", "font", "stylesheet")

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

_AUTOPLAY_JS = """
() => {
  document.querySelectorAll('video, audio').forEach((el) => {
    try {
      el.muted = true;
      const pending = el.play && el.play();
      if (pending && pending.catch) pending.catch(() => {});
    } catch (e) {}
  });
  ['button[class*="play" i]', '[class*="play-button" i]', '[aria-label*="play" i]'].forEach((sel) => {
    try {
      const node = document.querySelector(sel);
      if (node && node.click) node.click();
    } catch (e) {}
  });
}
"""

_PUPPETEER_PROBE_JS = r"""
const [url, exe, waitMs, timeoutMs, ua, blockAdsFlag, lightFlag] = process.argv.slice(1);
const blockAds = blockAdsFlag === '1' || blockAdsFlag === 'true';
const lightMode = lightFlag === '1' || lightFlag === 'true';
const AD_HOSTS = __AD_HOSTS__;
const AD_PATH_RE = /(?:^|[/_.-])(?:ads?|adserver|advert|advertisement|popunder|prebid|pagead|gampad|ad_banner|banner_ad|sponsored)(?:[/_.-]|$)/i;
const MEDIA_EXT_RE = /\.(?:m3u8|mpd|mp4|webm|mkv|mov|m4v|avi|flv|ts|3gp|ogv|mpg|mpeg|wmv|mp3|m4a|aac|ogg|oga|opus|wav|flac|wma)(?:$|[?#])/i;
let puppeteer;
try { puppeteer = require('puppeteer-core'); }
catch (e) { puppeteer = require('puppeteer'); }
function hostIsLocal(host) {
  host = String(host || '').toLowerCase().replace(/^\[|\]$/g, '');
  if (!host) return true;
  if (host === 'localhost' || host.endsWith('.localhost') || host.endsWith('.local')) return true;
  if (host === '::1' || host === '0.0.0.0') return true;
  if (/^127\./.test(host) || /^10\./.test(host) || /^169\.254\./.test(host)) return true;
  if (/^192\.168\./.test(host)) return true;
  const m = host.match(/^172\.(\d+)\./);
  if (m && Number(m[1]) >= 16 && Number(m[1]) <= 31) return true;
  return false;
}
function isAdUrl(target) {
  try {
    if (!/^https?:\/\//i.test(target)) return false;
    if (MEDIA_EXT_RE.test(target)) return false;
    const parsed = new URL(target);
    const host = (parsed.hostname || '').toLowerCase();
    for (const suffix of AD_HOSTS) {
      if (host === suffix || host.endsWith('.' + suffix)) return true;
    }
    return AD_PATH_RE.test(parsed.pathname || '');
  } catch (e) { return false; }
}
(async () => {
  const browser = await puppeteer.launch({
    executablePath: exe,
    headless: true,
    args: ['--autoplay-policy=no-user-gesture-required', '--mute-audio',
           '--disable-extensions', '--disable-component-extensions-with-background-pages',
           '--disable-default-apps', '--disable-sync', '--no-first-run',
           '--disable-background-networking',
           '--disable-features=Translate,OptimizationHints,MediaRouter'],
  });
  try {
    const page = await browser.newPage();
    if (ua) await page.setUserAgent(ua);
    await page.setViewport({ width: 1280, height: 720 });
    try { await page.setBypassServiceWorker(true); } catch (e) {}
    try { page.on('popup', (popup) => { try { popup.close(); } catch (e) {} }); } catch (e) {}
    const urls = [];
    const typed = [];
    let initialLocal = false;
    try { initialLocal = hostIsLocal(new URL(url).hostname); } catch (e) {}
    await page.setRequestInterception(true);
    page.on('request', (req) => {
      let target = '';
      try { target = req.url(); } catch (e) {}
      let allowed = /^https?:\/\//i.test(target);
      if (allowed && target !== url) {
        if (blockAds && isAdUrl(target)) allowed = false;
        if (allowed && lightMode) {
          try {
            const rt = req.resourceType();
            if (rt === 'image' || rt === 'font' || rt === 'stylesheet') allowed = false;
          } catch (e) {}
        }
        if (allowed) {
          try {
            const host = new URL(target).hostname;
            if (!initialLocal && hostIsLocal(host)) allowed = false;
          } catch (e) { allowed = false; }
        }
      }
      if (!allowed) {
        try { req.abort(); } catch (e) {}
        return;
      }
      if (target.length <= 4096 && urls.length < 256) urls.push(target);
      try { req.continue(); } catch (e) {}
    });
    page.on('response', (res) => {
      if (typed.length >= 128) return;
      try {
        const target = res.url();
        const headers = res.headers() || {};
        const ctype = String(headers['content-type'] || '').split(';')[0].trim().toLowerCase();
        if (target && target.length <= 4096 && ctype) {
          typed.push({ url: target, content_type: ctype });
        }
      } catch (e) {}
    });
    await page.goto(url, { waitUntil: 'domcontentloaded', timeout: Number(timeoutMs) });
    await new Promise((resolve) => setTimeout(resolve, Number(waitMs)));
    try {
      await page.evaluate(() => {
        document.querySelectorAll('video, audio').forEach((el) => {
          try {
            el.muted = true;
            const pending = el.play && el.play();
            if (pending && pending.catch) pending.catch(() => {});
          } catch (e) {}
        });
        ['button[class*="play" i]', '[class*="play-button" i]', '[aria-label*="play" i]'].forEach((sel) => {
          try {
            const node = document.querySelector(sel);
            if (node && node.click) node.click();
          } catch (e) {}
        });
      });
      await new Promise((resolve) => setTimeout(resolve, 900));
    } catch (e) {}
    const info = await page.evaluate(() => {
      const dom = [];
      document.querySelectorAll('video, source, audio').forEach((el) => {
        for (const attr of ['currentSrc', 'src']) {
          try { if (el[attr] && el[attr].length <= 4096) dom.push(el[attr]); } catch (e) {}
        }
        for (const attr of ['data-src', 'data-url', 'data-video', 'data-file',
                            'data-hls', 'data-mp4', 'data-stream']) {
          try {
            const value = el.getAttribute(attr);
            if (value && value.length <= 4096) dom.push(value);
          } catch (e) {}
        }
      });
      const resources = [];
      try {
        performance.getEntriesByType('resource').forEach((entry) => {
          if (entry && entry.name && entry.name.length <= 4096) resources.push(entry.name);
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
      typed: typed,
    }));
  } finally {
    try { await browser.close(); } catch (e) {}
  }
})().catch((err) => {
  console.error(String((err && err.stack) || err));
  process.exit(1);
});
"""
_PUPPETEER_PROBE_JS = _PUPPETEER_PROBE_JS.replace(
    "__AD_HOSTS__", json.dumps(list(_AD_HOST_SUFFIXES))
)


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


def _puppeteer_available() -> bool:
    return bool(node_executable() and puppeteer_resolve()[0])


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


class _NetworkPolicy:
    """Decide se o navegador pode acessar um destino (mesma regra do scraper).

    Páginas locais podem acessar a própria rede/LAN; páginas públicas nunca
    podem atingir loopback/rede privada — nem em redirecionamentos, nem em
    subrecursos (imagens, scripts, fetch). A resolução DNS é memorizada por
    host para não repetir ``getaddrinfo`` em cada requisição.
    """

    def __init__(self, initial_url: str, *, allow_private: bool = False):
        self.allow_private = bool(allow_private) or is_local_url(initial_url)
        self._cache: dict[tuple[str, str, int], bool] = {}

    def allows(self, target_url: str) -> bool:
        try:
            parts = validate_http_url(target_url)
        except UrlPolicyError:
            return False
        if self.allow_private:
            return True
        host = (parts.hostname or "").lower()
        port = effective_port(parts)
        key = (parts.scheme.lower(), host, port)
        cached = self._cache.get(key)
        if cached is None:
            cached = not (is_local_host(host) or resolves_to_local(host, port))
            self._cache[key] = cached
        return cached


def _typed_kind(content_type: object) -> str:
    ctype = str(content_type or "").split(";", 1)[0].strip().lower()
    return _CONTENT_TYPE_KINDS.get(ctype, "")


def _is_ad_or_tracker(url: str) -> bool:
    """True para URLs de anúncios/rastreadores/popunders conhecidos.

    URLs de mídia reconhecidas têm prioridade e nunca são bloqueadas.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    if classify_media_url(url) is not None:
        return False
    host = (parts.hostname or "").lower()
    if any(host == suffix or host.endswith("." + suffix) for suffix in _AD_HOST_SUFFIXES):
        return True
    return bool(_AD_PATH_RE.search(parts.path or ""))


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

    def add(value: object, source_rank: int, kind_hint: str = "") -> None:
        nonlocal counter
        if not isinstance(value, str):
            return
        text = value.strip()
        if not text or len(text) > _MAX_URL_LEN:
            return
        if text.lower().startswith(_BAD_SCHEMES):
            return
        absolute = accept_media_candidate(
            text, final_page, final_page, allow_private=allow_private
        )
        if not absolute:
            return
        info = classify_media_url(absolute)
        if info is not None:
            kind, subtype = info
        elif kind_hint in _KIND_RANK:
            # Resposta HTTP com Content-Type de mídia, mesmo sem extensão
            # reconhecível na URL (comum em HLS/DASH com URL opaca).
            kind, subtype = kind_hint, 1
        else:
            return
        counter += 1
        rank = (_KIND_RANK.get(kind, 9), source_rank, subtype, counter)
        existing = ranked.get(absolute)
        if existing is None or rank < existing:
            ranked[absolute] = rank

    def as_list(value: object) -> list:
        return value if isinstance(value, list) else []

    for value in as_list(probe.get("dom_urls")):
        add(value, 0)
    for value in as_list(probe.get("urls")):
        add(value, 1)
    for item in as_list(probe.get("typed")):
        if isinstance(item, dict):
            add(item.get("url"), 1, _typed_kind(item.get("kind") or item.get("content_type")))
    if not ranked:
        return None
    ordered = sorted(ranked.items(), key=lambda item: item[1])
    candidates = [url for url, _rank in ordered]
    best = candidates[0]
    kind_info = classify_media_url(best)
    kind = kind_info[0] if kind_info else ""
    if not kind:
        for item in as_list(probe.get("typed")):
            if isinstance(item, dict) and str(item.get("url") or "").strip() == best:
                kind = _typed_kind(item.get("kind") or item.get("content_type"))
                if kind:
                    break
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
def _ensure_playwright_driver() -> None:
    """Garante execução do Node embutido no Playwright em onefile Linux."""
    if os.name == "nt":
        return
    try:
        import playwright

        node = os.path.join(os.path.dirname(playwright.__file__), "driver", "node")
        if os.path.isfile(node) and not os.access(node, os.X_OK):
            os.chmod(node, 0o755)
    except Exception:
        pass


def _probe_playwright(
    url: str,
    browser_path: str,
    user_agent: str,
    timeout: float,
    wait_ms: int,
    allow_private: bool = False,
    block_ads: bool = True,
    light_mode: bool = False,
) -> dict | None:
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return None
    _ensure_playwright_driver()
    policy = _NetworkPolicy(url, allow_private=allow_private)
    urls: list[str] = []
    typed: list[dict] = []

    def on_request(request) -> None:
        if len(urls) >= _MAX_URLS:
            return
        try:
            target = str(request.url)
        except Exception:
            return
        if len(target) <= _MAX_URL_LEN:
            urls.append(target)

    def on_response(response) -> None:
        if len(typed) >= _MAX_TYPED:
            return
        try:
            target = str(response.url)
            headers = response.headers if isinstance(response.headers, dict) else {}
            ctype = (
                (headers.get("content-type") or "")
                .split(";", 1)[0].strip().lower()
            )
        except Exception:
            return
        if target and len(target) <= _MAX_URL_LEN and ctype:
            typed.append({"url": target, "content_type": ctype})

    def on_route(route) -> None:
        request = getattr(route, "request", None)
        try:
            target = str(request.url)
        except Exception:
            target = ""
        allowed = policy.allows(target)
        if allowed and target != url:
            if block_ads and _is_ad_or_tracker(target):
                allowed = False
            elif light_mode:
                rtype = str(getattr(request, "resource_type", "") or "").lower()
                if rtype in _LIGHT_BLOCK_TYPES:
                    allowed = False
        try:
            if allowed:
                route.continue_()
            else:
                route.abort()
        except Exception:
            pass

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=browser_path,
                headless=True,
                args=list(_BROWSER_ARGS),
            )
            try:
                context = browser.new_context(
                    user_agent=user_agent or None,
                    viewport={"width": 1280, "height": 720},
                    service_workers="block",
                )
                try:
                    context.route("**/*", on_route)
                except Exception:
                    pass
                page = context.new_page()

                def on_new_page(new_page) -> None:
                    try:
                        if new_page is not page:
                            new_page.close()
                    except Exception:
                        pass

                try:
                    context.on("page", on_new_page)
                except Exception:
                    pass
                page.on("request", on_request)
                page.on("response", on_response)
                page.goto(url, wait_until="domcontentloaded", timeout=int(timeout * 1000))
                page.wait_for_timeout(wait_ms)
                try:
                    # Alguns players só carregam o stream após iniciar o vídeo.
                    page.evaluate(_AUTOPLAY_JS)
                    page.wait_for_timeout(min(wait_ms, 900))
                except Exception:
                    pass
                info = page.evaluate(_DOM_PROBE_JS)
                if not isinstance(info, dict):
                    info = {}
                raw_href = str(info.get("href") or getattr(page, "url", "") or url)
                if len(raw_href) > _MAX_URL_LEN or not policy.allows(raw_href):
                    log.warning("navegador: destino final bloqueado pela política de rede")
                    return None
                resources = [
                    str(v) for v in (info.get("resources") or [])[:_MAX_DOM_URLS]
                    if len(str(v)) <= _MAX_URL_LEN
                ]
                return {
                    "urls": (urls + resources)[:_MAX_URLS],
                    "dom_urls": [
                        str(v) for v in (info.get("dom") or [])[:_MAX_DOM_URLS]
                        if len(str(v)) <= _MAX_URL_LEN
                    ],
                    "typed": typed[:_MAX_TYPED],
                    "page_url": raw_href,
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
    allow_private: bool = False,
    block_ads: bool = True,
    light_mode: bool = False,
) -> dict | None:
    node = node_executable()
    if not node:
        return None
    cmd = [
        node, "-e", _PUPPETEER_PROBE_JS,
        url, browser_path, str(wait_ms), str(int(timeout * 1000)), user_agent or "",
        "1" if block_ads else "0", "1" if light_mode else "0",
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
            env=node_env(),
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

        def _str_list(key: str, limit: int) -> list[str]:
            values = data.get(key)
            if not isinstance(values, list):
                return []
            return [
                str(v) for v in values[:limit]
                if isinstance(v, str) and len(v) <= _MAX_URL_LEN
            ]

        typed: list[dict] = []
        raw_typed = data.get("typed")
        if isinstance(raw_typed, list):
            for item in raw_typed[:_MAX_TYPED]:
                if not isinstance(item, dict):
                    continue
                target = item.get("url")
                ctype = _typed_kind(item.get("content_type") or item.get("kind"))
                if isinstance(target, str) and target and len(target) <= _MAX_URL_LEN and ctype:
                    typed.append({"url": target, "content_type": ctype})
        return {
            "urls": _str_list("urls", _MAX_URLS),
            "dom_urls": _str_list("dom", _MAX_DOM_URLS),
            "typed": typed,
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
    block_ads: bool = True,
    light_mode: bool = False,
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
    policy = _NetworkPolicy(url, allow_private=allow_private)
    used = backend
    if backend == "playwright":
        probe = _probe_playwright(
            url, browser_path, user_agent, timeout, wait_ms,
            allow_private=allow_private, block_ads=block_ads, light_mode=light_mode,
        )
        if not probe and _puppeteer_available():
            used = "puppeteer"
            probe = _probe_puppeteer(
                url, browser_path, user_agent, timeout, wait_ms,
                allow_private=allow_private, block_ads=block_ads, light_mode=light_mode,
            )
    else:
        probe = _probe_puppeteer(
            url, browser_path, user_agent, timeout, wait_ms,
            allow_private=allow_private, block_ads=block_ads, light_mode=light_mode,
        )
    if not probe:
        return None
    if not policy.allows(str(probe.get("page_url") or url)):
        log.warning("navegador: URL final bloqueada pela política de rede")
        return None
    media = build_media_from_probe(probe, url, allow_private=allow_private)
    if media:
        log.info(
            "navegador (%s): %d candidato(s), melhor tipo=%s",
            used, len(media.candidates), media.kind,
        )
    return media


__all__ = [
    "browser_fallback_available",
    "build_media_from_probe",
    "detect_backend",
    "discover_with_browser",
    "find_system_browser",
]

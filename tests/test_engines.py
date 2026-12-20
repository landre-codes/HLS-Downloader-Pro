"""Catálogo de motores, despacho no worker, fila e persistência no Bridge."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from hlsdl import config, engines
from hlsdl.bridge import Bridge
from hlsdl.deps import SPECS
from hlsdl.downloader import DownloadWorker
from hlsdl.engines import (
    DEFAULT_ENGINE,
    ENGINE_KEYS,
    ENGINES,
    EngineSpec,
    find_tool_binary,
    get_engine,
    tool_argv,
)
from hlsdl.model import DownloadModel
from hlsdl.netpolicy import sanitize_referer
from hlsdl.queue import QueueManager
from hlsdl.services.scraper import ScrapedMedia
from tests.conftest import process_until

WEBM_HEAD = b"\x1aE\xdf\xa3\x9f\x42\x86\x81\x01" + b"webm" + b"\x00" * 32


def _valid_probe() -> dict:
    return {
        "streams": [
            {"codec_type": "video", "codec_name": "vp9", "width": 320,
             "height": 240, "pix_fmt": "yuv420p", "duration": "10"},
            {"codec_type": "audio", "codec_name": "opus", "channels": 2,
             "duration": "10"},
        ],
        "format": {"duration": "10"},
    }


def _write_cookie_file(path: Path, host: str = "site.example") -> Path:
    path.write_text(
        f".{host}\tTRUE\t/\tFALSE\t0\tsession\tabc123\n",
        encoding="utf-8",
    )
    return path


# ------------------------------------------------------------------ catálogo
def test_catalog_matches_reference_engines():
    assert ENGINE_KEYS == (
        "yt-dlp",
        "yt-dlp-nightly",
        "yt-dlp-aria2c",
        "yt-dlp-ffmpeg",
        "gallery-dl",
        "you-get",
        "getsauce",
        "svtplay-dl",
        "aria2c",
        "wget",
        "custom",
    )
    assert DEFAULT_ENGINE == "yt-dlp"
    kinds = {spec.key: spec.kind for spec in ENGINES}
    assert kinds == {
        "yt-dlp": "ytdlp",
        "yt-dlp-nightly": "ytdlp",
        "yt-dlp-aria2c": "ytdlp",
        "yt-dlp-ffmpeg": "ytdlp",
        "gallery-dl": "cli",
        "you-get": "cli",
        "getsauce": "cli",
        "svtplay-dl": "cli",
        "aria2c": "direct",
        "wget": "direct",
        "custom": "custom",
    }
    spec_keys = {spec.key for spec in SPECS}
    for spec in ENGINES:
        if spec.tool:
            assert spec.tool in spec_keys, spec.key
        assert spec.description_key, spec.key


def test_get_engine_normalizes_unknown_keys():
    assert get_engine(None) is get_engine(DEFAULT_ENGINE)
    assert get_engine("") is get_engine(DEFAULT_ENGINE)
    assert get_engine("nao-existe").key == DEFAULT_ENGINE
    assert get_engine(" you-get ").key == "you-get"
    assert get_engine("yt-dlp-nightly").kind == "ytdlp"


def test_engine_labels_and_descriptions_exist_in_ui_catalog():
    js = (
        Path(__file__).resolve().parents[1]
        / "hlsdl" / "ui" / "i18n.js"
    ).read_text(encoding="utf-8")
    assert "var extraEngines" in js
    label_keys = {
        "yt-dlp": "engine_ytdlp",
        "yt-dlp-nightly": "engine_ytdlp_nightly",
        "yt-dlp-aria2c": "engine_ytdlp_aria2c",
        "yt-dlp-ffmpeg": "engine_ytdlp_ffmpeg",
        "gallery-dl": "engine_gallery_dl",
        "you-get": "engine_you_get",
        "getsauce": "engine_getsauce",
        "svtplay-dl": "engine_svtplay_dl",
        "aria2c": "engine_aria2c",
        "wget": "engine_wget",
        "custom": "engine_custom",
    }
    for spec in ENGINES:
        label_key = label_keys[spec.key]
        assert f"{label_key}:" in js, label_key
        assert f"{spec.description_key}:" in js, spec.description_key
    for key in ("engine_label", "engine_tip", "engine_custom_label",
                "engine_custom_placeholder", "engine_custom_tip"):
        assert f"{key}:" in js, key


def test_find_tool_binary_prefers_path_then_python_dirs(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "find_binary", lambda name: "/found/aria2c")
    assert find_tool_binary(("aria2c",)) == "/found/aria2c"

    monkeypatch.setattr(config, "find_binary", lambda name: "")
    exe_dir = tmp_path / "bin"
    exe_dir.mkdir()
    if os.name == "nt":
        target_dir = exe_dir / "Scripts"
        target_dir.mkdir()
        candidate = target_dir / "aria2c.exe"
    else:
        candidate = exe_dir / "aria2c"
    candidate.write_text("x", encoding="utf-8")
    monkeypatch.setattr(engines.sys, "executable", str(exe_dir / "python"))
    assert find_tool_binary(("aria2c",)) == str(candidate)
    assert find_tool_binary(("ferramenta-inexistente",)) == ""


def test_tool_argv_uses_binary_module_or_none(monkeypatch):
    custom = get_engine("custom")
    assert tool_argv(custom) is None

    cli = get_engine("gallery-dl")
    monkeypatch.setattr(engines, "find_tool_binary", lambda bins: "/usr/bin/gallery-dl")
    assert tool_argv(cli) == ["/usr/bin/gallery-dl"]

    monkeypatch.setattr(engines, "find_tool_binary", lambda bins: "")
    monkeypatch.setattr(config, "is_frozen", lambda: False)
    monkeypatch.setattr("importlib.util.find_spec", lambda name: object())
    assert tool_argv(cli) == [sys.executable, "-m", "gallery_dl"]

    monkeypatch.setattr(config, "is_frozen", lambda: True)
    assert tool_argv(cli) is None

    monkeypatch.setattr(config, "is_frozen", lambda: False)
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    assert tool_argv(cli) is None


# -------------------------------------------------------------------- worker
def test_worker_normalizes_engine_and_custom_command(tmp_path):
    default = DownloadWorker("https://site.example/v", str(tmp_path), engine="nope")
    assert default.engine == DEFAULT_ENGINE
    chosen = DownloadWorker(
        "https://site.example/v", str(tmp_path),
        engine="yt-dlp-aria2c", custom_command="  mytool {url}  ",
    )
    assert chosen.engine == "yt-dlp-aria2c"
    assert chosen.custom_command == "mytool {url}"


def test_ytdlp_argv_nightly_prefers_nightly_binary(monkeypatch, tmp_path):
    worker = DownloadWorker(
        "https://site.example/v", str(tmp_path), engine="yt-dlp-nightly"
    )
    monkeypatch.setattr(
        "hlsdl.downloader.find_tool_binary",
        lambda bins: "/opt/yt-dlp-nightly" if bins == ("yt-dlp-nightly",) else "",
    )
    assert worker._ytdlp_argv() == ["/opt/yt-dlp-nightly"]

    monkeypatch.setattr("hlsdl.downloader.find_tool_binary", lambda bins: "")
    monkeypatch.setattr(config, "is_frozen", lambda: True)
    monkeypatch.setattr("hlsdl.downloader.which", lambda name: "/usr/bin/yt-dlp")
    assert worker._ytdlp_argv() == ["/usr/bin/yt-dlp"]

    # O motor padrão nunca consulta o binário nightly.
    def _forbidden(bins):
        raise AssertionError("não deveria procurar yt-dlp-nightly")

    monkeypatch.setattr("hlsdl.downloader.find_tool_binary", _forbidden)
    assert worker._ytdlp_argv("yt-dlp") == ["/usr/bin/yt-dlp"]


def test_ytdlp_variants_require_tool_and_add_downloader(monkeypatch, tmp_path):
    for engine_key, tool in (
        ("yt-dlp-aria2c", "aria2c"),
        ("yt-dlp-ffmpeg", "ffmpeg"),
    ):
        worker = DownloadWorker(
            "https://site.example/v", str(tmp_path), engine=engine_key
        )
        monkeypatch.setattr(worker, "_ytdlp_argv", lambda: ["yt-dlp"])
        monkeypatch.setattr("hlsdl.downloader.find_tool_binary", lambda bins: "")
        ok, message = worker._run_ytdlp("https://site.example/v")
        assert ok is False
        assert tool in message

        monkeypatch.setattr(
            "hlsdl.downloader.find_tool_binary",
            lambda bins, tool=tool: f"/usr/bin/{tool}",
        )
        calls: list[list[str]] = []

        def fake_run(cmd, duration=None, is_ffmpeg=False, generic=False, calls=calls):
            calls.append(list(cmd))
            return True, "/tmp/out.mp4"

        monkeypatch.setattr(worker, "_run_process", fake_run)
        ok, path = worker._run_ytdlp("https://site.example/v")
        assert ok and path == "/tmp/out.mp4"
        cmd = calls[0]
        assert "--downloader" in cmd
        assert cmd[cmd.index("--downloader") + 1] == tool
        assert cmd[-1] == "https://site.example/v"


def test_ytdlp_fallback_engine_uses_standard_argv(monkeypatch, tmp_path):
    worker = DownloadWorker(
        "https://site.example/v", str(tmp_path), engine="gallery-dl"
    )
    argv_keys: list[str | None] = []

    def fake_argv(key=None):
        argv_keys.append(key)
        return ["yt-dlp"]

    monkeypatch.setattr(worker, "_ytdlp_argv", fake_argv)
    captured: list[list[str]] = []

    def fake_run(cmd, duration=None, is_ffmpeg=False, generic=False):
        captured.append(list(cmd))
        return True, "/tmp/out.mp4"

    monkeypatch.setattr(worker, "_run_process", fake_run)
    ok, _ = worker._run_ytdlp("https://site.example/v", engine_key=DEFAULT_ENGINE)
    assert ok
    assert argv_keys == ["yt-dlp"]
    assert "--downloader" not in captured[0]


def test_cli_engine_args_per_tool(monkeypatch, tmp_path):
    target = "https://site.example/watch/1"
    staging = str(tmp_path / "stage")
    worker = DownloadWorker(
        target, str(tmp_path), cookies="browser:Firefox", limit_rate="2M"
    )
    args = worker._cli_engine_args("gallery-dl", target, "", staging)
    assert args[:7] == ["--no-mtime", "--no-part", "--retries", "3", "-d", staging, "--cookies-from-browser"]
    assert args[7:] == ["firefox", "--limit-rate", "2M", target]

    cookies = _write_cookie_file(tmp_path / "cookies.txt")
    worker.cookies = f"file:{cookies}"
    args = worker._cli_engine_args("gallery-dl", target, "", staging)
    assert args[args.index("-C") + 1] == str(cookies)
    assert "--cookies-from-browser" not in args

    args = worker._cli_engine_args("you-get", target, "", staging)
    assert args[:6] == ["-o", staging, "--no-caption", "-t", "60", "-c"]
    assert args[6] == str(cookies)
    assert args[-1] == target

    args = worker._cli_engine_args("getsauce", target, "", staging)
    assert args == ["-O", staging, "-q", "-T", "15", target]

    referer = "https://site.example/watch/1?token=segredo"
    args = worker._cli_engine_args("svtplay-dl", target, referer, staging)
    assert args[:4] == ["-o", staging, "--force", "--http-header"]
    assert args[4] == "Referer=https://site.example/watch/1"
    assert "segredo" not in " ".join(args)
    assert args[5:7] == ["--cookies", "session=abc123"]
    assert args[-1] == target


def test_run_cli_engine_publishes_largest_media(monkeypatch, tmp_path):
    worker = DownloadWorker("https://site.example/gallery", str(tmp_path))
    monkeypatch.setattr("hlsdl.downloader.tool_argv", lambda spec: ["fake-gallery"])
    monkeypatch.setattr("hlsdl.downloader.probe_media", lambda path: _valid_probe())
    seen: dict = {}

    def fake_run(cmd, duration=None, is_ffmpeg=False, generic=False):
        assert generic is True
        staging = cmd[cmd.index("-d") + 1]
        seen["staging"] = staging
        Path(staging, "thumb.jpg").write_bytes(b"J" * 5000)
        Path(staging, "video.part").write_bytes(b"P" * 4000)
        Path(staging, "clip.webm").write_bytes(WEBM_HEAD)
        Path(staging, "info.json").write_text("{}", encoding="utf-8")
        return True, ""

    monkeypatch.setattr(worker, "_run_process", fake_run)
    ok, path = worker._run_cli_engine(
        get_engine("gallery-dl"), "https://site.example/gallery"
    )
    assert ok
    assert os.path.isfile(path)
    assert os.path.basename(path).startswith("vid_")
    assert path.endswith(".webm")
    assert Path(path).read_bytes() == WEBM_HEAD
    assert not os.path.exists(seen["staging"])


def test_run_cli_engine_errors_clean_staging(monkeypatch, tmp_path):
    target = "https://site.example/gallery"
    spec = get_engine("gallery-dl")
    worker = DownloadWorker(target, str(tmp_path))

    monkeypatch.setattr("hlsdl.downloader.tool_argv", lambda s: None)
    ok, message = worker._run_cli_engine(spec, target)
    assert ok is False and "gallery-dl" in message

    monkeypatch.setattr("hlsdl.downloader.tool_argv", lambda s: ["fake-gallery"])
    seen: dict = {}

    def empty_run(cmd, duration=None, is_ffmpeg=False, generic=False):
        seen["staging"] = cmd[cmd.index("-d") + 1]
        return True, ""

    monkeypatch.setattr(worker, "_run_process", empty_run)
    ok, message = worker._run_cli_engine(spec, target)
    assert ok is False and "gallery-dl" in message
    assert not os.path.exists(seen["staging"])

    monkeypatch.setattr(worker, "_run_process", lambda *a, **k: (False, "falhou"))
    ok, message = worker._run_cli_engine(spec, target)
    assert ok is False and message == "falhou"


def test_run_direct_engine_aria2c_and_wget(monkeypatch, tmp_path):
    for key, tool in (("aria2c", "aria2c"), ("wget", "wget")):
        outdir = tmp_path / key
        worker = DownloadWorker(
            "https://site.example/page", str(outdir),
            engine=key, limit_rate="1M",
        )
        monkeypatch.setattr("hlsdl.downloader.probe_media", lambda path: _valid_probe())
        monkeypatch.setattr(
            "hlsdl.downloader.tool_argv", lambda spec, tool=tool: [f"/bin/{tool}"]
        )
        captured: list[list[str]] = []
        staging_seen: list[str] = []

        def fake_run(
            cmd, duration=None, is_ffmpeg=False, generic=False,
            key=key, captured=captured, staging_seen=staging_seen,
        ):
            assert generic is True
            captured.append(list(cmd))
            if key == "aria2c":
                staging = cmd[cmd.index("--dir") + 1]
                staging_seen.append(staging)
                Path(staging, cmd[cmd.index("--out") + 1]).write_bytes(WEBM_HEAD)
            else:
                target = next(
                    arg.split("=", 1)[1]
                    for arg in cmd if arg.startswith("--output-document=")
                )
                staging_seen.append(str(Path(target).parent))
                Path(target).write_bytes(WEBM_HEAD)
            return True, ""

        monkeypatch.setattr(worker, "_run_process", fake_run)
        referer = "https://site.example/page?token=segredo"
        ok, path = worker._run_direct_engine(
            get_engine(key), "https://cdn.site.example/video", referer=referer
        )
        assert ok, key
        assert os.path.isfile(path) and path.endswith(".webm"), key
        assert os.path.basename(path).startswith("vid_"), key
        assert not os.path.exists(staging_seen[0]), key
        cmd = captured[0]
        assert cmd[0] == f"/bin/{tool}"
        assert cmd[-1] == "https://cdn.site.example/video"
        assert "segredo" not in " ".join(cmd)
        if key == "aria2c":
            assert "--max-download-limit=1M" in cmd
            assert "--referer" in cmd
        else:
            assert "--limit-rate=1M" in cmd
            assert "--referer=https://site.example/page" in cmd

        monkeypatch.setattr("hlsdl.downloader.tool_argv", lambda spec: None)
        ok, message = worker._run_direct_engine(
            get_engine(key), "https://cdn.site.example/video"
        )
        assert ok is False and tool in message


def test_direct_engine_resolves_page_media_and_routes_manifests(monkeypatch, tmp_path):
    worker = DownloadWorker(
        "https://site.example/watch/1", str(tmp_path), engine="aria2c"
    )
    monkeypatch.setattr(
        worker, "_discover",
        lambda url: ScrapedMedia(
            url="https://cdn.site.example/live/master.m3u8",
            kind="hls",
            title="Ao vivo",
            page_url="https://site.example/watch/1",
        ),
    )
    ffmpeg_calls: list[str] = []

    def fake_ffmpeg(media_url):
        ffmpeg_calls.append(media_url)
        return True, "/tmp/live.mp4"

    monkeypatch.setattr(worker, "_run_ffmpeg", fake_ffmpeg)
    ok, path = worker._run_primary_engine("https://site.example/watch/1")
    assert ok and path == "/tmp/live.mp4"
    assert ffmpeg_calls == ["https://cdn.site.example/live/master.m3u8"]

    monkeypatch.setattr(worker, "_discover", lambda url: None)
    ok, _ = worker._run_primary_engine("https://site.example/sem-midia")
    assert ok is False


def test_direct_engine_downloads_direct_media_without_scraping(monkeypatch, tmp_path):
    worker = DownloadWorker(
        "https://site.example/page", str(tmp_path), engine="wget"
    )
    calls: list[tuple] = []
    monkeypatch.setattr(
        worker, "_discover",
        lambda url: (_ for _ in ()).throw(AssertionError("não deve raspar")),
    )
    monkeypatch.setattr(
        worker, "_run_direct_engine",
        lambda spec, target, referer="": (
            calls.append((spec.key, target, referer)) or (True, "/tmp/v.mp4")
        ),
    )
    ok, path = worker._run_primary_engine("https://cdn.site.example/video.mp4")
    assert ok and path == "/tmp/v.mp4"
    assert calls == [("wget", "https://cdn.site.example/video.mp4", "")]


def test_run_custom_replaces_placeholders_and_validates(monkeypatch, tmp_path):
    target = "https://site.example/page?x=1"
    empty = DownloadWorker(target, str(tmp_path), engine="custom")
    ok, message = empty._run_custom(target)
    assert ok is False and "vazio" in message.lower()

    cookies = _write_cookie_file(tmp_path / "cookies.txt")
    worker = DownloadWorker(
        target, str(tmp_path), engine="custom",
        cookies=f"file:{cookies}",
        custom_command=(
            'my-tool --url {url} --dir "{outdir}" '
            "--cookies {cookies} --ref {referer}"
        ),
    )
    monkeypatch.setattr("hlsdl.downloader.probe_media", lambda path: _valid_probe())
    captured: list[list[str]] = []
    staging_seen: list[str] = []

    def fake_run(cmd, duration=None, is_ffmpeg=False, generic=False):
        assert generic is True
        captured.append(list(cmd))
        staging = cmd[cmd.index("--dir") + 1]
        staging_seen.append(staging)
        Path(staging, "clip.webm").write_bytes(WEBM_HEAD)
        return True, ""

    monkeypatch.setattr(worker, "_run_process", fake_run)
    ok, path = worker._run_custom(target)
    assert ok and os.path.isfile(path) and path.endswith(".webm")
    cmd = captured[0]
    assert cmd[0] == "my-tool"
    assert cmd[cmd.index("--url") + 1] == target
    assert cmd[cmd.index("--dir") + 1] == staging_seen[0]
    assert cmd[cmd.index("--cookies") + 1] == str(cookies)
    assert cmd[cmd.index("--ref") + 1] == sanitize_referer(target)
    assert not os.path.exists(staging_seen[0])


def test_split_command_handles_quotes():
    assert DownloadWorker._split_command('tool --flag "two words"') == [
        "tool", "--flag", "two words",
    ]
    assert DownloadWorker._split_command("tool 'single arg'") == [
        "tool", "single arg",
    ]


def test_publish_engine_output_validates_and_uses_title(monkeypatch, tmp_path):
    monkeypatch.setattr("hlsdl.downloader.probe_media", lambda path: _valid_probe())
    worker = DownloadWorker(
        "https://site.example/v", str(tmp_path), naming_mode="title"
    )
    folder = tmp_path / "stage"
    folder.mkdir()
    bad = folder / "bad.mp4"
    bad.write_bytes(b"<html><body>login</body></html>")
    ok, message = worker._publish_engine_output(str(bad), "https://site.example/v")
    assert ok is False and "preservado" in message

    ok, _ = worker._publish_engine_output("", "https://site.example/v")
    assert ok is False

    good = folder / "clip.webm"
    good.write_bytes(WEBM_HEAD)
    worker._discovered = ScrapedMedia(
        url="https://site.example/v", title="Meu: Vídeo?"
    )
    ok, path = worker._publish_engine_output(str(good), "https://site.example/v")
    assert ok and os.path.isfile(path)
    assert os.path.basename(path).startswith("Meu Vídeo [")
    assert path.endswith("].webm")


def test_find_output_file_ignores_non_media(tmp_path):
    worker = DownloadWorker("https://site.example/v", str(tmp_path))
    folder = tmp_path / "stage"
    folder.mkdir()
    (folder / "video.part").write_bytes(b"P" * 9000)
    (folder / "thumb.jpg").write_bytes(b"J" * 8000)
    media = folder / "small.mp4"
    media.write_bytes(b"M" * 10)
    assert worker._find_output_file(str(folder)) == str(media)


# ------------------------------------------------------------- run() fallback
def test_run_falls_back_to_default_ytdlp_when_primary_fails(monkeypatch, tmp_path):
    worker = DownloadWorker(
        "https://site.example/page", str(tmp_path), engine="gallery-dl"
    )
    calls: list[tuple] = []
    monkeypatch.setattr(
        worker, "_run_primary_engine",
        lambda target: (calls.append(("primary", target)) or (False, "falhou")),
    )

    def fake_ytdlp(target, referer=None, engine_key=None):
        calls.append(("ytdlp", target, engine_key))
        return True, str(tmp_path / "ok.mp4")

    monkeypatch.setattr(worker, "_run_ytdlp", fake_ytdlp)
    succeeded: list[str] = []
    monkeypatch.setattr(worker, "_succeed", lambda path: succeeded.append(path))
    worker.run()
    assert calls == [
        ("primary", "https://site.example/page"),
        ("ytdlp", "https://site.example/page", DEFAULT_ENGINE),
    ]
    assert succeeded == [str(tmp_path / "ok.mp4")]


def test_run_emits_cancelled_when_engine_is_cancelled(monkeypatch, tmp_path):
    worker = DownloadWorker(
        "https://site.example/page", str(tmp_path), engine="you-get"
    )

    def fake_primary(target):
        worker._cancel = True
        return False, "cancelado"

    monkeypatch.setattr(worker, "_run_primary_engine", fake_primary)
    cancelled: list[str] = []
    finished: list[bool] = []
    worker.cancelled.connect(cancelled.append)
    worker.finished.connect(lambda: finished.append(True))
    worker.run()
    assert cancelled == ["https://site.example/page"]
    assert finished == [True]


# ----------------------------------------------------------- fila e bridge
def test_queue_passes_engine_and_custom_command(qapp):
    seen: dict = {}

    class _Worker(DownloadWorker):
        def __init__(self, **kwargs):
            seen.update(kwargs)
            super().__init__(**kwargs)

        def run(self) -> None:  # type: ignore[override]
            self.finished.emit()

    manager = QueueManager(
        DownloadModel([]), outdir="out", concurrency=1, worker_factory=_Worker
    )
    manager.setEngine("invalido")
    assert manager._engine == DEFAULT_ENGINE
    manager.setEngine("you-get")
    manager.setCustomCommand("  mytool {url}  ")
    manager.addText("https://site.example/1")
    manager.start()
    assert process_until(qapp, lambda: bool(seen), timeout=15)
    manager.shutdown(timeout=3)
    assert seen["engine"] == "you-get"
    assert seen["custom_command"] == "mytool {url}"


def test_bridge_persists_engine_and_custom_command(qapp, tmp_path, fake_deps):
    settings = str(tmp_path / "s.ini")
    b = Bridge(
        QueueManager(DownloadModel([]), outdir="out"), "out",
        settings_path=settings, deps=fake_deps,
    )
    b.setEngine("gallery-dl")
    b.setCustomCommand("  mytool {url} {outdir}  ")
    assert b.manager._engine == "gallery-dl"
    assert b.single_manager._engine == "gallery-dl"
    assert b.manager._custom_command == "mytool {url} {outdir}"

    b2 = Bridge(
        QueueManager(DownloadModel([]), outdir="out"), "out",
        settings_path=settings, deps=fake_deps,
    )
    assert b2.engine == "gallery-dl"
    assert b2.customCommand == "mytool {url} {outdir}"
    assert b2.manager._engine == "gallery-dl"
    assert b2.single_manager._custom_command == "mytool {url} {outdir}"

    b2.setEngine("nao-existe")
    assert b2.engine == DEFAULT_ENGINE
    assert b2.manager._engine == DEFAULT_ENGINE


def test_engine_spec_is_immutable():
    spec = EngineSpec("k", "custom")
    try:
        spec.key = "outro"  # type: ignore[misc]
    except Exception as exc:  # FrozenInstanceError
        assert "frozen" in type(exc).__name__.lower() or "cannot assign" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("EngineSpec deveria ser imutável")


# ------------------------------------------- fallback final por navegador
def test_run_uses_browser_fallback_when_scraper_finds_nothing(monkeypatch, tmp_path):
    worker = DownloadWorker("https://site.example/app", str(tmp_path))
    attempts: list[tuple] = []
    monkeypatch.setattr(worker, "_run_primary_engine", lambda target: (False, "falhou"))
    monkeypatch.setattr(worker, "_discover", lambda url: None)
    browser_media = ScrapedMedia(
        url="https://cdn.site.example/rendered.m3u8",
        kind="hls",
        title="Player JS",
        candidates=["https://cdn.site.example/rendered.m3u8"],
        page_url="https://site.example/app",
    )
    monkeypatch.setattr(worker, "_discover_with_browser", lambda: browser_media)
    monkeypatch.setattr(
        worker, "_run_ytdlp",
        lambda target, referer=None, engine_key=None: (
            attempts.append(("ytdlp", target)) or (False, "yt-dlp falhou")
        ),
    )
    monkeypatch.setattr(
        worker, "_run_ffmpeg",
        lambda target: (
            attempts.append(("ffmpeg", target)) or (True, str(tmp_path / "out.mp4"))
        ),
    )
    titles: list[str] = []
    worker.titleChanged.connect(titles.append)
    succeeded: list[str] = []
    monkeypatch.setattr(worker, "_succeed", lambda path: succeeded.append(path))
    worker.run()
    assert attempts[0] == ("ytdlp", "https://cdn.site.example/rendered.m3u8")
    # HLS descoberto pelo navegador também cai para o ffmpeg.
    assert ("ffmpeg", "https://cdn.site.example/rendered.m3u8") in attempts
    assert succeeded == [str(tmp_path / "out.mp4")]
    assert titles == ["Player JS"]


def test_run_skips_browser_fallback_when_cancelled(monkeypatch, tmp_path):
    worker = DownloadWorker("https://site.example/app", str(tmp_path))
    monkeypatch.setattr(worker, "_run_primary_engine", lambda target: (False, "falhou"))

    def fake_discover(url):
        worker._cancel = True
        return None

    monkeypatch.setattr(worker, "_discover", fake_discover)
    monkeypatch.setattr(
        worker, "_discover_with_browser",
        lambda: (_ for _ in ()).throw(AssertionError("não deve abrir navegador")),
    )
    cancelled: list[str] = []
    worker.cancelled.connect(cancelled.append)
    worker.run()
    assert cancelled == ["https://site.example/app"]


def test_run_browser_fallback_failure_reports_no_stream(monkeypatch, tmp_path):
    worker = DownloadWorker("https://site.example/app", str(tmp_path))
    monkeypatch.setattr(worker, "_run_primary_engine", lambda target: (False, "motor falhou"))
    monkeypatch.setattr(worker, "_discover", lambda url: None)
    monkeypatch.setattr(worker, "_discover_with_browser", lambda: None)
    failed: list[tuple] = []
    worker.failed.connect(lambda url, msg: failed.append((url, msg)))
    worker.run()
    assert failed and failed[0][0] == "https://site.example/app"
    assert "motor falhou" in failed[0][1]


def test_attempt_candidates_prefers_http_download_for_direct_media(monkeypatch, tmp_path):
    worker = DownloadWorker("https://site.example/page", str(tmp_path))
    calls: list[tuple] = []
    monkeypatch.setattr(
        worker, "_run_ytdlp",
        lambda target, referer=None, engine_key=None: (
            calls.append(("ytdlp", target)) or (False, "sem yt-dlp")
        ),
    )
    monkeypatch.setattr(
        worker, "_run_http_download",
        lambda cand, referer="": (
            calls.append(("http", cand)) or (True, str(tmp_path / "v.mp4"))
        ),
    )
    ok, path = worker._attempt_candidates(
        ["https://cdn.site.example/clip.mp4"], None, ""
    )
    assert ok and path.endswith("v.mp4")
    assert calls == [
        ("ytdlp", "https://cdn.site.example/clip.mp4"),
        ("http", "https://cdn.site.example/clip.mp4"),
    ]

def test_http_download_drops_cookie_and_referer_on_cross_origin_redirect(monkeypatch, tmp_path):
    import requests

    cookies = _write_cookie_file(tmp_path / "cookies.txt", "origin.example")
    seen: list[tuple[str, dict]] = []

    class FakeResponse:
        def __init__(self, status, headers=None, chunks=None):
            self.status_code = status
            self.headers = headers or {}
            self._chunks = chunks or []

        def close(self):
            pass

        def iter_content(self, size):
            yield from self._chunks

    class FakeSession:
        def close(self):
            pass

        def get(self, url, headers=None, **kwargs):
            seen.append((url, dict(headers or {})))
            if len(seen) == 1:
                return FakeResponse(302, {"Location": "https://cdn.other.example/video.mp4"})
            return FakeResponse(200, {"Content-Type": "video/mp4"}, [b"\x00" * 64])

    monkeypatch.setattr(requests, "Session", FakeSession)
    worker = DownloadWorker(
        "https://origin.example/watch", str(tmp_path / "out"),
        cookies=f"file:{cookies}",
    )
    monkeypatch.setattr(worker, "_looks_like_non_video", lambda path: False)
    monkeypatch.setattr(worker, "_media_extension", lambda path: "mp4")
    ok, out = worker._run_http_download(
        "https://origin.example/video.mp4", referer="https://origin.example/watch"
    )
    assert ok and os.path.isfile(out)
    assert seen[0][1].get("Cookie") == "session=abc123"
    assert seen[0][1].get("Referer") == "https://origin.example/watch"
    assert "Cookie" not in seen[1][1]
    assert "Referer" not in seen[1][1]


def test_http_download_keeps_cookie_and_referer_on_same_origin_redirect(monkeypatch, tmp_path):
    import requests

    cookies = _write_cookie_file(tmp_path / "cookies.txt", "origin.example")
    seen: list[tuple[str, dict]] = []

    class FakeResponse:
        def __init__(self, status, headers=None, chunks=None):
            self.status_code = status
            self.headers = headers or {}
            self._chunks = chunks or []

        def close(self):
            pass

        def iter_content(self, size):
            yield from self._chunks

    class FakeSession:
        def close(self):
            pass

        def get(self, url, headers=None, **kwargs):
            seen.append((url, dict(headers or {})))
            if len(seen) == 1:
                return FakeResponse(302, {"Location": "https://origin.example/cdn/video.mp4"})
            return FakeResponse(200, {"Content-Type": "video/mp4"}, [b"\x00" * 64])

    monkeypatch.setattr(requests, "Session", FakeSession)
    worker = DownloadWorker(
        "https://origin.example/watch", str(tmp_path / "out"),
        cookies=f"file:{cookies}",
    )
    monkeypatch.setattr(worker, "_looks_like_non_video", lambda path: False)
    monkeypatch.setattr(worker, "_media_extension", lambda path: "mp4")
    ok, _out = worker._run_http_download(
        "https://origin.example/video.mp4", referer="https://origin.example/watch"
    )
    assert ok
    assert seen[1][1].get("Cookie") == "session=abc123"
    assert seen[1][1].get("Referer") == "https://origin.example/watch"


def test_cache_thumbnail_drops_referer_on_cross_origin_redirect(monkeypatch, tmp_path):
    import requests

    from hlsdl import downloader as dl

    seen: list[tuple[str, dict]] = []

    class FakeResponse:
        def __init__(self, status, headers=None, chunks=None):
            self.status_code = status
            self.headers = headers or {}
            self._chunks = chunks or []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def close(self):
            pass

        def iter_content(self, size):
            yield from self._chunks

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def close(self):
            pass

        def get(self, url, headers=None, **kwargs):
            seen.append((url, dict(headers or {})))
            if url == "https://origin.example/thumb.jpg":
                return FakeResponse(302, {"Location": "https://cdn.other.example/thumb.jpg"})
            return FakeResponse(
                200, {"Content-Type": "image/jpeg"}, [b"\xff\xd8\xff\xe0" + b"J" * 32]
            )

    monkeypatch.setattr(requests, "Session", FakeSession)
    monkeypatch.setattr(dl.config, "thumbs_dir", lambda: str(tmp_path / "thumbs"))
    worker = DownloadWorker("https://origin.example/watch", str(tmp_path / "out"))
    out = worker._cache_thumbnail(
        "https://origin.example/thumb.jpg", "https://origin.example/watch"
    )
    assert out and os.path.isfile(out)
    assert seen[0][1].get("Referer") == "https://origin.example/watch"
    assert "Referer" not in seen[1][1]

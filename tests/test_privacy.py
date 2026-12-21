"""Privacidade: nível de log e limpeza seletiva de dados locais."""

from __future__ import annotations

import logging
from pathlib import Path

from hlsdl import log_settings, privacy
from hlsdl.bridge import Bridge
from hlsdl.model import DownloadModel
from hlsdl.model import make_item as make_download_item
from hlsdl.queue import QueueManager
from hlsdl.status import Status

ROOT = Path(__file__).resolve().parents[1]


def _ui() -> Path:
    return ROOT / "hlsdl" / "ui"


def test_log_level_normalization_and_cli_priority():
    logger = logging.getLogger()
    before = logger.level
    try:
        log_settings.set_cli_verbose(False)
        assert log_settings.normalize_log_level("DEBUG") == "debug"
        assert log_settings.normalize_log_level("nope") == "info"
        assert log_settings.apply_log_level("warning") == "warning"
        assert logger.level == logging.WARNING
        assert log_settings.apply_log_level("debug") == "debug"
        assert logger.level == logging.DEBUG
        # --verbose da linha de comando tem prioridade.
        log_settings.set_cli_verbose(True)
        assert log_settings.apply_log_level("warning") == "debug"
        assert logger.level == logging.DEBUG
    finally:
        log_settings.set_cli_verbose(False)
        logger.setLevel(before)


def test_bridge_persists_log_level(qapp, tmp_path, fake_deps):
    logger = logging.getLogger()
    before = logger.level
    log_settings.set_cli_verbose(False)
    try:
        settings = str(tmp_path / "s.ini")
        bridge = Bridge(
            QueueManager(DownloadModel([]), outdir="out"),
            "out",
            settings_path=settings,
            deps=fake_deps,
        )
        assert bridge.logLevel == "info"
        changes: list[str] = []
        bridge.logLevelChanged.connect(changes.append)
        bridge.setLogLevel("warning")
        assert bridge.logLevel == "warning"
        assert logger.level == logging.WARNING
        assert changes == ["warning"]
        bridge.setLogLevel("warning")
        assert changes == ["warning"]
        restored = Bridge(
            QueueManager(DownloadModel([]), outdir="out"),
            "out",
            settings_path=settings,
            deps=fake_deps,
        )
        assert restored.logLevel == "warning"
        assert logger.level == logging.WARNING
        restored.setLogLevel("invalido")
        assert restored.logLevel == "info"
        assert logger.level == logging.INFO
    finally:
        log_settings.set_cli_verbose(False)
        logger.setLevel(before)


def test_clear_log_files_truncates_active_and_removes_backups(tmp_path):
    log = tmp_path / "app.log"
    crash = tmp_path / "crash.log"
    crash.write_text("falha\n", encoding="utf-8")
    handler = logging.FileHandler(log, encoding="utf-8")
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        logging.getLogger("hlsdl.test.privacy").warning("mensagem sensivel")
        handler.flush()
        assert log.stat().st_size > 0
        backups = [tmp_path / "app.log.1", tmp_path / "app.log.2"]
        for backup in backups:
            backup.write_text("antigo\n", encoding="utf-8")
        cleared, errors = privacy.clear_log_files([str(log)], [str(crash)])
        assert errors == []
        assert cleared >= 3
        assert log.stat().st_size == 0
        assert crash.stat().st_size == 0
        assert all(not backup.exists() for backup in backups)
        # O handler continua funcional depois da limpeza.
        handler.emit(logging.LogRecord("t", logging.INFO, __file__, 1, "ok", (), None))
        handler.flush()
        assert log.stat().st_size > 0
    finally:
        root.removeHandler(handler)
        handler.close()


def test_clear_thumbnails_and_catalog_are_idempotent(tmp_path):
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    (thumbs / "a.jpg").write_bytes(b"img")
    ok, errors = privacy.clear_thumbnails(str(thumbs))
    assert ok and errors == [] and not thumbs.exists()
    assert privacy.clear_thumbnails(str(thumbs)) == (True, [])

    catalog = tmp_path / "catalog.sqlite3"
    for suffix in ("", "-wal", "-shm", "-journal"):
        Path(str(catalog) + suffix).write_bytes(b"x")
    removed, errors = privacy.clear_catalog(str(catalog))
    assert removed and errors == []
    assert not any(Path(str(catalog) + suffix).exists() for suffix in ("", "-wal", "-shm", "-journal"))
    assert privacy.clear_catalog(str(catalog)) == (False, [])


def test_bridge_clear_local_data_removes_selected_items(qapp, tmp_path, fake_deps, monkeypatch):
    from hlsdl.bridge_parts import settings as settings_mixin

    out = tmp_path / "out"
    out.mkdir()
    state = tmp_path / "queue.json"
    state.write_text('{"downloads": [], "compression": []}', encoding="utf-8")
    manager = QueueManager(DownloadModel([]), outdir=str(out))
    bridge = Bridge(
        manager,
        str(out),
        settings_path=str(tmp_path / "s.ini"),
        state_path=str(state),
        deps=fake_deps,
        defer_detection=True,
    )
    bridge.setLanguage("pt")
    finished = make_download_item(1, "https://site.example/1")
    finished["status"] = Status.DONE
    manager.model.add(finished)
    bridge._recovery_messages = ["aviso"]

    sidecar = out / "clip.mp4.hlsdl.json"
    sidecar.write_text("{}", encoding="utf-8")
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    (thumbs / "t.jpg").write_bytes(b"img")
    catalog = tmp_path / "catalog.sqlite3"
    catalog.write_bytes(b"db")
    Path(str(catalog) + "-wal").write_bytes(b"wal")
    log = tmp_path / "app.log"
    log.write_text("linha\n", encoding="utf-8")
    backup = tmp_path / "app.log.1"
    backup.write_text("antigo\n", encoding="utf-8")
    crash = tmp_path / "crash.log"
    crash.write_text("c\n", encoding="utf-8")

    monkeypatch.setattr(settings_mixin, "log_path", lambda: str(log))
    monkeypatch.setattr(settings_mixin, "crash_log_path", lambda: str(crash))
    monkeypatch.setattr(settings_mixin, "thumbs_dir", lambda: str(thumbs))
    monkeypatch.setattr(settings_mixin, "catalog_path", lambda: str(catalog))
    monkeypatch.setattr(settings_mixin, "is_frozen", lambda: True)
    monkeypatch.setattr(settings_mixin, "app_dir", lambda: str(tmp_path / "app"))

    messages: list[str] = []
    bridge.notifyText.connect(messages.append)
    recovery_changes: list[bool] = []
    bridge.recoveryChanged.connect(lambda: recovery_changes.append(True))
    bridge.clearLocalData(True, True, True, True, True, True)
    assert messages and "limpos" in messages[-1]
    assert log.read_text(encoding="utf-8") == ""
    assert not backup.exists()
    assert crash.read_text(encoding="utf-8") == ""
    assert not thumbs.exists()
    assert not catalog.exists()
    assert not Path(str(catalog) + "-wal").exists()
    assert not sidecar.exists()
    assert not state.exists()
    assert manager.items == []
    assert bridge._recovery_messages == []
    assert recovery_changes == [True]


def test_bridge_clear_local_data_blocked_while_active(qapp, tmp_path, fake_deps):
    bridge = Bridge(
        QueueManager(DownloadModel([]), outdir=str(tmp_path)),
        str(tmp_path),
        settings_path=str(tmp_path / "s.ini"),
        state_path=str(tmp_path / "queue.json"),
        deps=fake_deps,
        defer_detection=True,
    )
    bridge.setLanguage("pt")
    bridge._queue_active = True
    messages: list[str] = []
    bridge.notifyText.connect(messages.append)
    bridge.clearLocalData(True, False, False, False, False, False)
    assert messages and "Pare" in messages[-1]


def test_privacy_settings_and_dialog_wiring():
    settings = (_ui() / "pages" / "SettingsPage.qml").read_text(encoding="utf-8")
    assert 'objectName: "logLevelCombo"' in settings
    assert "bridge.logLevel" in settings
    assert "bridge.setLogLevel(currentValue)" in settings
    assert 'objectName: "clearLocalDataButton"' in settings
    assert "appRoot.openClearDataDialog()" in settings
    assert 'objectName: "browserBlockAdsSwitch"' in settings
    assert 'objectName: "browserLightModeSwitch"' in settings
    assert "bridge.browserBlockAds" in settings
    assert "bridge.setBrowserBlockAds(checked)" in settings
    assert "bridge.browserLightMode" in settings
    assert "bridge.setBrowserLightMode(checked)" in settings
    for key in ("cfg_block_ads", "cfg_block_ads_tip", "cfg_light_mode", "cfg_light_mode_tip"):
        assert f"strings.{key}" in settings, key
    assert "strings.cfg_privacy_title" in settings
    assert "strings.cfg_privacy_hint" in settings
    assert "strings.cfg_cookies_privacy" in settings
    for key in ("log_level_info", "log_level_debug", "log_level_warning"):
        assert f"strings.{key}" in settings, key

    dialog = (_ui() / "dialogs" / "ClearDataDialog.qml").read_text(encoding="utf-8")
    assert "AppDialogSurface" in dialog
    assert "standardButtons: Dialog.NoButton" in dialog
    assert "enabled: dialog.anyChecked" in dialog
    assert "bridge.clearLocalData(" in dialog
    for name in (
        "clearDataLogs", "clearDataThumbs", "clearDataCatalog",
        "clearDataQueue", "clearDataSidecars", "clearDataRecovery",
    ):
        assert name in dialog, name
    for key in (
        "clear_data_title", "clear_data_subtitle", "clear_data_logs",
        "clear_data_thumbnails", "clear_data_catalog", "clear_data_queue",
        "clear_data_sidecars", "clear_data_recovery", "clear_data_confirm",
        "clear_data_none",
    ):
        assert f"dialog.strings.{key}" in dialog, key

    main = (_ui() / "main.qml").read_text(encoding="utf-8")
    assert "ClearDataDialog {" in main
    assert 'objectName: "clearDataDialog"' in main
    assert "function openClearDataDialog()" in main


def test_bridge_persists_browser_blocking_options(qapp, tmp_path, fake_deps):
    settings = str(tmp_path / "s.ini")
    bridge = Bridge(
        QueueManager(DownloadModel([]), outdir="out"),
        "out",
        settings_path=settings,
        deps=fake_deps,
    )
    assert bridge.browserBlockAds is True
    assert bridge.browserLightMode is False
    ads_changes: list[bool] = []
    light_changes: list[bool] = []
    bridge.browserBlockAdsChanged.connect(ads_changes.append)
    bridge.browserLightModeChanged.connect(light_changes.append)
    bridge.setBrowserBlockAds(False)
    bridge.setBrowserLightMode(True)
    assert bridge.browserBlockAds is False
    assert bridge.browserLightMode is True
    assert ads_changes == [False]
    assert light_changes == [True]
    assert bridge.manager._browser_block_ads is False
    assert bridge.manager._browser_light_mode is True
    assert bridge.single_manager._browser_block_ads is False
    assert bridge.single_manager._browser_light_mode is True
    # Idempotente.
    bridge.setBrowserBlockAds(False)
    assert ads_changes == [False]
    restored = Bridge(
        QueueManager(DownloadModel([]), outdir="out"),
        "out",
        settings_path=settings,
        deps=fake_deps,
    )
    assert restored.browserBlockAds is False
    assert restored.browserLightMode is True
    assert restored.manager._browser_block_ads is False
    assert restored.single_manager._browser_light_mode is True


def test_worker_and_queue_forward_browser_blocking_options(qapp, tmp_path, monkeypatch):
    from hlsdl.downloader import DownloadWorker
    from tests.conftest import process_until

    captured: dict = {}

    def fake_discover(url, user_agent="", **kwargs):
        captured.update(url=url, user_agent=user_agent, **kwargs)
        return None

    monkeypatch.setattr("hlsdl.downloader.discover_with_browser", fake_discover)
    worker = DownloadWorker(
        "https://site.example/v", str(tmp_path),
        browser_block_ads=False, browser_light_mode=True,
    )
    assert worker._discover_with_browser() is None
    assert captured["block_ads"] is False
    assert captured["light_mode"] is True
    assert captured["url"] == "https://site.example/v"

    seen: dict = {}

    class _Worker(DownloadWorker):
        def __init__(self, **kwargs):
            seen.update(kwargs)
            super().__init__(**kwargs)

        def run(self) -> None:  # type: ignore[override]
            self.finished.emit()

    manager = QueueManager(
        DownloadModel([]), outdir=str(tmp_path / "out"), concurrency=1,
        worker_factory=_Worker,
    )
    manager.setBrowserBlockAds(False)
    manager.setBrowserLightMode(True)
    manager.addText("https://site.example/1")
    manager.start()
    assert process_until(qapp, lambda: bool(seen), timeout=15)
    manager.shutdown(timeout=3)
    assert seen["browser_block_ads"] is False
    assert seen["browser_light_mode"] is True

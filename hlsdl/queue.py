"""Gerenciador da fila: escala workers, limita concorrência e mantém o modelo.

O gerente opera sobre a MESMA lista de itens do :class:`DownloadModel`
(``model.items()``), eliminando a dessincronização que existia quando remoções
afetavam apenas uma das duas listas.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from PySide6.QtCore import Property, QObject, QThread, QUrl, Signal, Slot

from .downloader import DownloadWorker
from .engines import DEFAULT_ENGINE, get_engine
from .formats import FORMAT_MODES
from .i18n import translator
from .jobs import JobThreadRegistry
from .model import DownloadModel, make_item
from .status import ACTIVE, FINAL, Status
from .urlutils import extract_urls, normalize_url

WorkerFactory = Callable[..., DownloadWorker]


def human_size(value: int) -> str:
    """Formata bytes para exibição (mesma base usada pelo QML)."""
    n = float(max(0, int(value)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TB"


class QueueManager(QObject):
    """Coordena a fila: um worker+thread por item ativo, com limite."""

    statsChanged = Signal(int, int, int, int, int)  # aguardando, baixando, ok, erro, cancelado
    outdirChanged = Signal(str)
    itemUpdated = Signal(object)  # um item da fila mudou (dict)
    queueStateChanged = Signal(bool, bool)  # ativo, pausado
    itemsChanged = Signal()  # estrutura/estado persistente mudou

    def __init__(
        self,
        model: DownloadModel,
        outdir: str,
        concurrency: int = 3,
        worker_factory: WorkerFactory = DownloadWorker,
        parent: QObject | None = None,
        catalog_path: str | None = None,
    ):
        super().__init__(parent)
        self.model = model
        self.items: list[dict] = model.items()  # lista única e compartilhada
        self._outdir = os.path.abspath(os.path.expanduser(outdir))
        try:
            self._concurrency = max(1, int(concurrency))
        except (TypeError, ValueError):
            self._concurrency = 1
        self._active = False
        self._paused = False
        self._running = 0
        self._threads = JobThreadRegistry()
        self._counter = 0
        self._cookies = ""
        self._limit_rate = ""
        self._fragments = 1
        self._format_mode = "video_audio"
        self._quality = "best"
        self._container = "mp4"
        self._codec = "copy"
        self._compress_level = "medium"
        self._naming_mode = "id"
        self._engine = DEFAULT_ENGINE
        self._custom_command = ""
        self._browser_block_ads = True
        self._browser_light_mode = False
        self._worker_factory = worker_factory
        self.catalog_path = catalog_path
        self._translate: Callable[..., str] = translator("pt")

    # ------------------------------------------------------------ propriedades
    @property
    def worker_factory(self) -> WorkerFactory:
        """Fábrica usada pela fila (também reaproveitada pela fila individual)."""
        return self._worker_factory

    @Property(str, notify=outdirChanged)
    def outdir(self) -> str:
        return self._outdir

    @outdir.setter
    def outdir(self, value: str) -> None:
        value = os.path.abspath(os.path.expanduser(value))
        if value != self._outdir:
            self._outdir = value
            self.outdirChanged.emit(value)

    @Property(bool, notify=queueStateChanged)
    def isActive(self) -> bool:
        return self._active

    @Property(bool, notify=queueStateChanged)
    def isPaused(self) -> bool:
        return self._paused

    def set_translator(self, fn: Callable[..., str]) -> None:
        self._translate = fn

    @Slot(str)
    def setCookies(self, cookies: str) -> None:
        self._cookies = cookies or ""

    @Slot(str)
    def setLimitRate(self, rate: str) -> None:
        self._limit_rate = (rate or "").strip()

    @Slot(int)
    def setFragments(self, n: int) -> None:
        self._fragments = max(1, int(n))

    @Slot(str)
    def setFormatMode(self, mode: str) -> None:
        """Define o modo de extração: video_audio | video_only | audio_only."""
        self._format_mode = mode if mode in FORMAT_MODES else "video_audio"

    @Slot(str)
    def setQuality(self, quality: str) -> None:
        """Limite de altura do vídeo (ex.: "1080") ou "best"."""
        self._quality = quality or "best"

    @Slot(str)
    def setContainer(self, container: str) -> None:
        """Contêiner/formato de saída (mp4, mkv, webm, avi, mov, mp3, ...)."""
        self._container = container or "mp4"

    @Slot(str)
    def setCodec(self, codec: str) -> None:
        """Compressão de vídeo: copy (sem reencode), h264 ou h265."""
        self._codec = codec or "copy"

    @Slot(str)
    def setCompressLevel(self, level: str) -> None:
        """Nível de compressão: light | medium | strong."""
        self._compress_level = level or "medium"

    @Slot(str)
    def setNamingMode(self, mode: str) -> None:
        """Nome do arquivo: id (hash estável) ou title (título da página)."""
        self._naming_mode = mode or "id"

    @Slot(str)
    def setEngine(self, engine: str) -> None:
        """Motor de download escolhido (ver ``hlsdl.engines``)."""
        self._engine = get_engine(engine).key

    @Slot(str)
    def setCustomCommand(self, command: str) -> None:
        """Comando do motor ``custom`` (placeholders {url}/{outdir}/...)."""
        self._custom_command = (command or "").strip()

    @Slot(bool)
    def setBrowserBlockAds(self, enabled: bool) -> None:
        """Bloqueia anúncios/rastreadores no fallback por navegador."""
        self._browser_block_ads = bool(enabled)

    @Slot(bool)
    def setBrowserLightMode(self, enabled: bool) -> None:
        """Modo leve: bloqueia imagens/fontes/CSS no fallback por navegador."""
        self._browser_light_mode = bool(enabled)

    @Slot(int)
    def setConcurrency(self, n: int) -> None:
        self._concurrency = max(1, int(n))
        if self._active and not self._paused:
            self._pump()

    @Slot(str)
    def setOutdir(self, path: str) -> None:
        self.outdir = path

    def active_urls(self) -> list[str]:
        """URLs whose worker may still be writing, regardless of row status."""
        return [
            item.get("url", "")
            for item in self.items
            if item.get("status") not in FINAL or item.get("id") in self._threads
        ]

    def has_active_url(self, url: str) -> bool:
        target = normalize_url(url)
        return any(
            normalize_url(item.get("url", "")) == target
            and (item.get("status") not in FINAL or item.get("id") in self._threads)
            for item in self.items
        )

    # ------------------------------------------------------------- adição
    @Slot(str)
    def addText(self, text: str, exclude: list | None = None) -> list:
        """Adiciona os links extraídos de ``text``, ignorando duplicados ativos.

        ``exclude`` permite que a fila do lote ignore URLs que já estão ativas
        em outra fila (Download Individual), evitando dois workers escrevendo
        o mesmo arquivo de saída.

        Retorna ``[adicionados, duplicados_ignorados]``. Links finalizados
        podem ser re-adicionados (forma de tentar de novo).
        """
        urls = extract_urls(text)
        existing = {
            normalize_url(i["url"]) for i in self.items if i["status"] not in FINAL
        }
        for value in exclude or []:
            normalized = normalize_url(str(value))
            if normalized:
                existing.add(normalized)
        added = 0
        skipped = 0
        for url in urls:
            norm = normalize_url(url)
            if norm in existing:
                skipped += 1
                continue
            existing.add(norm)
            self._counter += 1
            item = make_item(self._counter, url)
            self.model.add(item)
            self.itemUpdated.emit(item)
            added += 1
        if added:
            # A fila pode estar ativa com vagas livres (menos itens que a
            # concorrência); sem isto, novos links só começariam quando um
            # download antigo terminasse.
            if self._active and not self._paused:
                self._pump()
            self._emit_stats()
            self.itemsChanged.emit()
        return [added, skipped]

    def restore_items(self, entries: list[dict]) -> int:
        """Restore a persisted snapshot as WAITING items (never auto-start)."""
        existing = {normalize_url(i["url"]) for i in self.items}
        restored = 0
        for entry in entries:
            url = str(entry.get("url") or "").strip()
            normalized = normalize_url(url)
            if not url or normalized in existing:
                continue
            existing.add(normalized)
            self._counter += 1
            item = make_item(self._counter, url)
            title = str(entry.get("title") or "").strip()
            if title:
                item["title"] = title
            self.model.add(item)
            restored += 1
        if restored:
            self._emit_stats()
            self.itemsChanged.emit()
        return restored

    # ------------------------------------------------------------- controle
    @Slot()
    def start(self) -> None:
        self._active = True
        self._paused = False
        self._pump()
        self._emit_stats()
        self._emit_state()

    @Slot()
    def pause(self) -> None:
        """Para de agendar novos itens (os ativos continuam até terminar)."""
        self._paused = True
        self._emit_stats()
        self._emit_state()

    @Slot()
    def resume(self) -> None:
        self._paused = False
        if self._active:
            self._pump()
        self._emit_stats()
        self._emit_state()

    @Slot()
    def cancelAll(self) -> None:
        """Cancela os itens pendentes e interrompe os ativos."""
        self._active = False
        self._paused = False
        for item in self.items:
            if item["status"] == Status.WAITING or item["status"] in ACTIVE:
                self._set_status(item, Status.CANCELLED)
        for _, worker, _ in list(self._threads.values()):
            worker.cancel()
        self._emit_state()
        self.itemsChanged.emit()

    @Slot()
    def clearFinished(self) -> None:
        """Remove da fila os itens em estado final (ok/erro/cancelado)."""
        rows = [
            i for i, it in enumerate(self.items)
            if it["status"] in FINAL and it["id"] not in self._threads
        ]
        if rows:
            self.model.remove_rows(rows)
            self._emit_stats()
            self.itemsChanged.emit()

    @Slot(int)
    def cancelItem(self, row: int) -> None:
        """Cancela um único item (pendente ou em execução)."""
        if not (0 <= row < len(self.items)):
            return
        item = self.items[row]
        if item["status"] in ACTIVE:
            entry = self._threads.get(item["id"])
            if entry:
                entry[1].cancel()
            self._set_status(item, Status.CANCELLED)
        elif item["status"] == Status.WAITING:
            self._set_status(item, Status.CANCELLED)

    @Slot(int)
    def removeItem(self, row: int) -> None:
        """Remove um item (cancelando se estiver ativo)."""
        if not (0 <= row < len(self.items)):
            return
        item = self.items[row]
        if item["status"] in ACTIVE or item["status"] == Status.WAITING:
            self.cancelItem(row)
        elif item["id"] in self._threads:
            self._threads[item["id"]][1].cancel()
        try:
            current = self.items.index(item)
        except ValueError:
            return
        self.model.remove_rows([current])
        self._emit_stats()
        self.itemsChanged.emit()

    @Slot(int)
    def retryItem(self, row: int) -> None:
        """Reenfileira um item em estado final com a mesma URL."""
        if not (0 <= row < len(self.items)):
            return
        item = self.items[row]
        if item["status"] not in FINAL:
            return
        if item["id"] in self._threads:
            # The previous worker is still unwinding; launching now would
            # overwrite its scheduler entry and strand the new thread.
            return
        item["status"] = Status.WAITING
        item["progress"] = 0.0
        item["speed"] = "—"
        item["size"] = "—"
        item["error"] = ""
        item.pop("path", None)
        item.pop("thumb", None)
        self._touch(item)
        self._emit_stats()
        self.itemsChanged.emit()
        if self._active and not self._paused:
            self._pump()

    @Slot(int, str)
    def editUrl(self, row: int, new_url: str) -> bool:
        """Edita a URL de um item parado e o reenfileira. Retorna True se ok."""
        if not (0 <= row < len(self.items)):
            return False
        new_url = (new_url or "").strip()
        if not new_url:
            return False
        parsed = extract_urls(new_url)
        if len(parsed) != 1:
            return False
        new_url = parsed[0]
        item = self.items[row]
        if item["status"] in ACTIVE:
            return False  # não edita em andamento
        if item["id"] in self._threads:
            return False  # worker anterior ainda terminando
        if normalize_url(new_url) == normalize_url(item["url"]):
            return True  # nada mudou
        existing = {
            normalize_url(i["url"])
            for i in self.items
            if i is not item and i["status"] not in FINAL
        }
        if normalize_url(new_url) in existing:
            return False  # viraria duplicado
        item["url"] = new_url
        item["title"] = new_url
        item["status"] = Status.WAITING
        item["progress"] = 0.0
        item["speed"] = "—"
        item["size"] = "—"
        item["error"] = ""
        item.pop("path", None)
        item.pop("thumb", None)
        self._touch(item)
        if self._active and not self._paused:
            self._pump()
        self._emit_stats()
        self.itemsChanged.emit()
        return True

    @Slot()
    def clearAll(self) -> None:
        self.cancelAll()
        rows = list(range(len(self.items)))
        if rows:
            self.model.remove_rows(rows)
            self._emit_stats()
            self.itemsChanged.emit()

    def shutdown(self, timeout: float = 6.0) -> None:
        """Cancela tudo e aguarda as threads terminarem (chamado ao fechar).

        A proteção contra ``QThread`` viva (``0xC0000409``) e a espera ficam
        em :func:`hlsdl.lifecycle.shutdown_threads`.
        """
        self._threads.shutdown(
            timeout=timeout,
            label="thread de download",
            cancel=self.cancelAll,
        )
        self._running = len(self._threads)

    # ------------------------------------------------------------- agendador
    def _pump(self) -> None:
        """Dispara workers até atingir o limite de concorrência."""
        if not self._active or self._paused:
            return
        while self._running < self._concurrency:
            nxt = next((i for i in self.items if i["status"] == Status.WAITING), None)
            if nxt is None:
                break
            self._launch(nxt)

    def _launch(self, item: dict) -> None:
        """Cria QThread + worker para um item."""
        item["status"] = Status.ANALYZING
        self._touch(item)

        thread = QThread(self)
        worker = self._worker_factory(
            url=item["url"],
            outdir=self._outdir,
            use_ffmpeg_hls=True,
            cookies=self._cookies,
            limit_rate=self._limit_rate,
            fragments=self._fragments,
            format_mode=self._format_mode,
            quality=self._quality,
            container=self._container,
            # Download e compressão são fluxos separados: o download preserva
            # o codec original e a recompressão fica na aba Compressão.
            codec="copy",
            compress_level="medium",
            naming_mode=self._naming_mode,
            engine=self._engine,
            custom_command=self._custom_command,
            browser_block_ads=self._browser_block_ads,
            browser_light_mode=self._browser_light_mode,
            translate=self._translate,
            catalog_path=self.catalog_path,
        )
        worker.moveToThread(thread)

        # O worker guarda o item para que os slots do manager (que vive na
        # thread da GUI) saibam a qual linha o sinal pertence. Conectar a
        # métodos QObject — em vez de lambdas — garante entrega enfileirada
        # quando o sinal é emitido de outra thread.
        worker._queue_item = item
        worker.progressChanged.connect(self._worker_progress)
        worker.statusChanged.connect(self._worker_status)
        worker.titleChanged.connect(self._worker_title)
        worker.succeeded.connect(self._worker_success)
        worker.failed.connect(self._worker_failure)
        worker.cancelled.connect(self._worker_cancelled)
        worker.thumbnailReady.connect(self._worker_thumb)

        # Ciclo de vida da thread: ela é liberada em ``_on_thread_done``,
        # depois de ``finished`` e de limpar ``worker._queue_item``.  O
        # ``deleteLater`` só é chamado nesse ponto (nunca durante o run), o
        # que evita o wrapper apontando para C++ já destruído.
        thread.started.connect(worker.run)
        worker.finished.connect(thread.quit)
        thread.finished.connect(lambda it=item: self._on_thread_done(it))

        self._threads[item["id"]] = (thread, worker, item)
        self._running += 1
        self._emit_stats()
        thread.start()

    # ----------------------------------------------------- callbacks (main)
    def _sender_item(self) -> dict | None:
        """Item associado ao worker que emitiu o sinal.

        Os slots abaixo são chamados na thread da GUI porque o receptor é o
        próprio ``QueueManager``. ``sender()`` identifica o worker; o item é
        guardado nele em ``_launch``.
        """
        worker = self.sender()
        item = getattr(worker, "_queue_item", None)
        return item if isinstance(item, dict) else None

    @Slot(float, str, str)
    def _worker_progress(self, pct: float, speed: str, size: str) -> None:
        item = self._sender_item()
        if item is not None:
            self._on_progress(item, pct, speed, size)

    @Slot(str)
    def _worker_status(self, status: str) -> None:
        item = self._sender_item()
        if item is not None:
            self._on_status(item, status)

    @Slot(str)
    def _worker_title(self, title: str) -> None:
        item = self._sender_item()
        if item is not None:
            self._on_title(item, title)

    @Slot(str, str)
    def _worker_success(self, url: str, path: str) -> None:
        item = self._sender_item()
        if item is not None:
            self._on_success(item, path)

    @Slot(str, str)
    def _worker_failure(self, url: str, error: str) -> None:
        item = self._sender_item()
        if item is not None:
            self._on_failure(item, error)

    @Slot(str)
    def _worker_cancelled(self, url: str) -> None:
        item = self._sender_item()
        if item is not None:
            self._on_cancelled(item)

    @Slot(str)
    def _worker_thumb(self, path: str) -> None:
        item = self._sender_item()
        if item is not None:
            self._on_thumb(item, path)

    def _on_progress(self, item: dict, pct: float, speed: str, size: str) -> None:
        item["progress"] = pct
        item["speed"] = speed
        if size != "—":
            item["size"] = size
        self._touch(item)

    def _on_status(self, item: dict, status: str) -> None:
        try:
            self._set_status(item, Status(status))
        except ValueError:
            pass

    def _on_title(self, item: dict, title: str) -> None:
        if title:
            item["title"] = title
            self._touch(item)

    def _on_success(self, item: dict, path: str) -> None:
        item["status"] = Status.DONE
        item["progress"] = 100.0
        item["speed"] = "—"
        item["path"] = path
        item["title"] = item.get("title") or os.path.basename(path)
        try:
            item["size"] = human_size(os.path.getsize(path))
        except OSError:
            pass
        self._touch(item)
        self._emit_stats()
        self.itemsChanged.emit()

    def _on_failure(self, item: dict, error: str) -> None:
        item["status"] = Status.ERROR
        item["error"] = error
        item["speed"] = "—"
        self._touch(item)
        self._emit_stats()
        self.itemsChanged.emit()

    def _on_cancelled(self, item: dict) -> None:
        item["status"] = Status.CANCELLED
        self._touch(item)
        self._emit_stats()
        self.itemsChanged.emit()

    def _on_thumb(self, item: dict, path: str) -> None:
        if path:
            item["thumb"] = QUrl.fromLocalFile(path).toString()
            self._touch(item)

    def _on_thread_done(self, item: dict) -> None:
        """Uma thread terminou -> libera a vaga e dispara o próximo item."""
        self._threads.pop(item["id"], None)  # registry cleans worker/thread
        self._running = max(0, self._running - 1)
        self._pump()
        self._emit_stats()

    # ------------------------------------------------------------- helpers
    def _set_status(self, item: dict, status: Status) -> None:
        item["status"] = status
        self._touch(item)
        self._emit_stats()

    def _touch(self, item: dict) -> None:
        row = self.model.index_of(item)
        if row >= 0:
            self.model.touch(row)
        self.itemUpdated.emit(item)

    def _emit_stats(self) -> None:
        waiting = sum(1 for i in self.items if i["status"] == Status.WAITING)
        downloading = sum(1 for i in self.items if i["status"] in ACTIVE)
        done = sum(1 for i in self.items if i["status"] == Status.DONE)
        errors = sum(1 for i in self.items if i["status"] == Status.ERROR)
        cancelled = sum(1 for i in self.items if i["status"] == Status.CANCELLED)
        self.statsChanged.emit(waiting, downloading, done, errors, cancelled)
        # Fila ociosa (nada pendente/ativo e nenhuma thread viva): volta ao
        # estado inicial para o botão "Iniciar Fila" reaparecer.
        if (
            self._active
            and not self._paused
            and waiting == 0
            and downloading == 0
            and not self._threads
        ):
            self._active = False
            self._emit_state()

    def _emit_state(self) -> None:
        self.queueStateChanged.emit(self._active, self._paused)

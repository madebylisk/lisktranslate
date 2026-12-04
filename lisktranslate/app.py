"""LiskTranslate window: regions, capture loop, and the text panel."""

from __future__ import annotations

import queue
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from lisktranslate import anki, config, win32
from lisktranslate.capture import (
    dip_rect_to_physical,
    grab_screen,
    grab_window,
    physical_rect_to_dip,
)
from lisktranslate.detect import FrameTracker
from lisktranslate.dictionary import Dictionary, Passage, dictionary_ready
from lisktranslate.dictionary_window import DictionaryWindow
from lisktranslate.history_window import HistoryWindow
from lisktranslate.history_log import HistoryLog
from lisktranslate.furigana import Furigana, Token, with_readings
from lisktranslate.layout import japanese_text, split_speaker
from lisktranslate.ocr_engine import OcrService
from lisktranslate.panel import TEXT_STYLES, TextPanel, text_style
from lisktranslate.region import RegionFrame
from lisktranslate.translate import Translator


def normalize_layouts(raw) -> dict[str, dict]:
    if not isinstance(raw, dict):
        return {}
    layouts = {}
    for name, record in raw.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(record, dict):
            continue
        regions = []
        for item in record.get("regions") or []:
            if not isinstance(item, dict) or not {"x", "y", "w", "h"} <= item.keys():
                continue
            rel = item.get("rel")
            regions.append(
                {
                    "x": int(item["x"]),
                    "y": int(item["y"]),
                    "w": int(item["w"]),
                    "h": int(item["h"]),
                    "rel": [int(value) for value in rel] if isinstance(rel, (list, tuple)) and len(rel) == 4 else None,
                }
            )
        layouts[name.strip()] = {
            "bound_title": str(record.get("bound_title") or ""),
            "regions": regions,
        }
    return layouts


class _Worker(QThread):
    status = Signal(str)
    batch_done = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self._queue: queue.Queue = queue.Queue()
        self.service: OcrService | None = None
        self.want_english = True
        self._translator: Translator | None = None

    def submit(self, batch: list[tuple[int, object]]) -> None:
        self._queue.put(("ocr", batch))

    def submit_translations(self, batch: list[tuple[int, str]]) -> None:
        self._queue.put(("translate", batch))

    def stop(self) -> None:
        self._queue.put(None)

    def _translate_rows(self, rows: list[dict]) -> None:
        pending = []
        for row in rows:
            if row["err"]:
                continue
            source = japanese_text(row["text"])
            row["text"] = source
            if source:
                pending.append(row)
        if not self.want_english or not pending:
            return
        try:
            if self._translator is None:
                self._translator = Translator()
            translated = self._translator.english_many(
                [split_speaker(row["text"])[1] for row in pending]
            )
        except Exception as exc:
            message = str(exc)
            for row in pending:
                row["err"] = message
            return
        for row, english in zip(pending, translated):
            row["english"] = english

    def run(self) -> None:
        try:
            self.service = OcrService()
            self.status.emit(self.service.status_line)
        except Exception as exc:
            self.status.emit(str(exc))
            self.service = None
        while True:
            job = self._queue.get()
            if job is None:
                return
            kind, batch = job
            rows = []
            if kind == "translate":
                for region_id, text in batch:
                    rows.append({"id": region_id, "text": text, "english": "", "err": ""})
            else:
                for region_id, image in batch:
                    if self.service is None or not self.service.available:
                        message = self.service.status_line if self.service else "OCR is unavailable."
                        rows.append({"id": region_id, "text": "", "english": "", "err": message})
                        continue
                    try:
                        text = japanese_text(self.service.recognize(image))
                    except Exception as exc:
                        rows.append({"id": region_id, "text": "", "english": "", "err": str(exc)})
                        continue
                    rows.append({"id": region_id, "text": text, "english": "", "err": ""})
            self._translate_rows(rows)
            results = [(kind, row["id"], row["text"], row["english"], row["err"]) for row in rows]
            engine = self.service.engine_name if self.service else "unavailable"
            self.batch_done.emit((results, engine))


class _DictWorker(QThread):
    status = Signal(str)
    page_ready = Signal(int, object)

    def __init__(self) -> None:
        super().__init__()
        self._queue: queue.Queue = queue.Queue()
        self._dictionary: Dictionary | None = None

    def submit(self, generation: int, passages) -> None:
        self._queue.put((generation, passages))

    def stop(self) -> None:
        self._queue.put(None)

    def _shutdown(self) -> None:
        dictionary = self._dictionary
        self._dictionary = None
        if dictionary is None:
            return
        jam = dictionary._jam
        dictionary._jam = None
        context = getattr(jam, "_Jamdict__jm_ctx", None)
        if context is not None:
            try:
                context.close()
            except Exception:
                pass
            setattr(jam, "_Jamdict__jm_ctx", None)

    def run(self) -> None:
        try:
            while True:
                job = self._queue.get()
                if job is None:
                    return
                while True:
                    try:
                        newer = self._queue.get_nowait()
                    except queue.Empty:
                        break
                    if newer is None:
                        return
                    job = newer
                generation, passages = job
                if self._dictionary is None:
                    try:
                        if not dictionary_ready():
                            self.status.emit("Downloading the offline dictionary…")
                        self._dictionary = Dictionary()
                        self.status.emit("")
                    except Exception as exc:
                        self.status.emit(f"Dictionary unavailable. {exc}")
                        continue
                try:
                    self.page_ready.emit(generation, self._dictionary.explain(passages))
                except Exception as exc:
                    self.status.emit(f"Dictionary unavailable. {exc}")
        finally:
            self._shutdown()


class _AnkiWorker(QThread):
    decks_ready = Signal(object)
    add_done = Signal(str, str, str, str)

    def __init__(self) -> None:
        super().__init__()
        self._queue: queue.Queue = queue.Queue()
        self._stopping = False

    def submit_decks(self) -> None:
        self._queue.put(("decks",))

    def submit_add(self, deck: str, gloss, tag: str) -> None:
        self._queue.put(("add", deck, gloss, tag))

    def stop(self) -> None:
        self._stopping = True
        self._queue.put(None)

    def run(self) -> None:
        while not self._stopping:
            job = self._queue.get()
            if job is None or self._stopping:
                return
            try:
                self._dispatch(job)
            except Exception as exc:
                self._fail(job, str(exc))

    def _dispatch(self, job) -> None:
        if job[0] == "decks":
            self._emit_decks()
            return
        if job[0] == "add":
            _kind, deck, gloss, tag = job
            self._emit_add(deck, gloss, tag)

    def _emit_decks(self) -> None:
        try:
            self.decks_ready.emit(("ok", anki.deck_names()))
        except anki.AnkiError as exc:
            kind = "offline" if exc.offline else "error"
            self.decks_ready.emit((kind, exc.detail if exc.offline else str(exc)))

    def _emit_add(self, deck: str, gloss, tag: str) -> None:
        try:
            status = anki.add_word(deck, gloss, extra_tag=tag)
        except anki.AnkiError as exc:
            kind = "offline" if exc.offline else "error"
            self.add_done.emit(deck, gloss.written, kind, exc.detail if exc.offline else str(exc))
            return
        self.add_done.emit(deck, gloss.written, status, "")

    def _fail(self, job, message: str) -> None:
        if job[0] == "add":
            gloss = job[2]
            self.add_done.emit(job[1], getattr(gloss, "written", ""), "error", message)
            return
        self.decks_ready.emit(("error", message))


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("LiskTranslate")
        self.regions: list[RegionFrame] = []
        self.trackers: dict[int, FrameTracker] = {}
        self.bound_hwnd = 0
        self.bound_title = ""
        self._next_id = 1
        self._inflight = False
        self._translate_after = False
        self._translate_retry = False
        self._translate_failures = 0
        self._picking = False
        self._saw_click = False
        self._closing = False
        self._ticks = 0
        self._dict_worker: _DictWorker | None = None
        self._anki_worker: _AnkiWorker | None = None
        self._dict_generation = 0
        self._dict_signature: tuple | None = None
        self._dictionary_placed = False
        self._history_placed = False
        self._saved = config.load()
        self._history_dir = str(self._saved.get("history_dir") or "")
        self._history_log = HistoryLog(Path(self._history_dir) if self._history_dir else None)
        self._layouts = normalize_layouts(self._saved.get("layouts"))
        self._layout_name = str(self._saved.get("layout") or "")
        if self._layout_name not in self._layouts:
            self._layout_name = ""
        self._layout_draft = bool(self._saved.get("layout_draft")) and not self._layout_name
        self.furigana = self._load_furigana()
        self._build()
        self._restore()
        self.worker = _Worker()
        self.worker.want_english = self.english_box.isChecked()
        self.worker.status.connect(self._set_engine)
        self.worker.batch_done.connect(self._on_batch)
        self.worker.start()
        if self.dictionary_box.isChecked():
            self._on_dictionary(True)
        if self.history_box.isChecked():
            self._on_history(True)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(100)
        self._pick_timer = QTimer(self)
        self._pick_timer.timeout.connect(self._poll_pick)

    def _load_furigana(self) -> Furigana | None:
        try:
            return Furigana()
        except Exception:
            return None

    def _build(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        self.status = QLabel("Starting OCR…")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color: #a1a1aa;")
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        self.add_button = QPushButton("Add region")
        self.remove_button = QPushButton("Remove")
        self.bind_button = QPushButton("Bind window")
        self.pause_button = QPushButton("Pause")
        self.pause_button.setCheckable(True)
        self.add_button.clicked.connect(self._add_default_region)
        self.remove_button.clicked.connect(self._remove_menu)
        self.bind_button.clicked.connect(self._toggle_bind)
        self.pause_button.toggled.connect(self._on_pause)
        buttons.addWidget(self.add_button)
        buttons.addWidget(self.remove_button)
        buttons.addWidget(self.bind_button)
        buttons.addWidget(self.pause_button)
        layout.addLayout(buttons)

        layouts = QHBoxLayout()
        self.layout_box = QComboBox()
        self.layout_box.setPlaceholderText("Layout")
        self.layout_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.layout_box.setToolTip("Switch between saved region layouts")
        self.layout_box.activated.connect(self._on_layout_picked)
        self.new_layout_button = QPushButton("New")
        self.new_layout_button.setToolTip("Start a blank layout. The saved one stays as it is.")
        self.new_layout_button.clicked.connect(self._new_layout)
        self.save_layout_button = QPushButton("Save")
        self.save_layout_button.setToolTip("Save these regions under a name")
        self.save_layout_button.clicked.connect(self._save_layout_as)
        self.delete_layout_button = QPushButton("Delete")
        self.delete_layout_button.setToolTip("Delete the selected layout")
        self.delete_layout_button.clicked.connect(self._delete_layout)
        layouts.addWidget(self.layout_box, 1)
        layouts.addWidget(self.new_layout_button)
        layouts.addWidget(self.save_layout_button)
        layouts.addWidget(self.delete_layout_button)
        layout.addLayout(layouts)

        self.furigana_box = QCheckBox("Furigana")
        self.furigana_box.setChecked(bool(self._saved.get("furigana", True)))
        if self.furigana is None:
            self.furigana_box.setChecked(False)
            self.furigana_box.setEnabled(False)
        self.english_box = QCheckBox("English")
        self.english_box.setChecked(bool(self._saved.get("english", True)))
        self.spacing_box = QCheckBox("Spacing")
        self.spacing_box.setToolTip("Separate words and particles")
        self.spacing_box.setChecked(bool(self._saved.get("spacing", True)))
        if self.furigana is None:
            self.spacing_box.setChecked(False)
            self.spacing_box.setEnabled(False)
        self.click_box = QCheckBox("Click through")
        self.click_box.setChecked(bool(self._saved.get("click_through", False)))
        self.hide_box = QCheckBox("Hide frames")
        self.hide_box.setChecked(bool(self._saved.get("hide_frames", False)))
        self.dictionary_box = QCheckBox("Dictionary")
        self.dictionary_box.setToolTip("Look up kanji offline")
        self.dictionary_box.setChecked(bool(self._saved.get("dictionary", False)))
        self.history_box = QCheckBox("History")
        self.history_box.setToolTip("Japanese and English from this session")
        self.history_box.setChecked(bool(self._saved.get("history", False)))
        self.furigana_box.toggled.connect(self._on_options)
        self.spacing_box.toggled.connect(self._on_options)
        self.english_box.toggled.connect(self._on_english)
        self.click_box.toggled.connect(self._on_options)
        self.hide_box.toggled.connect(self._on_options)
        self.dictionary_box.toggled.connect(self._on_dictionary)
        self.history_box.toggled.connect(self._on_history)
        self.text_size_label = QLabel("Text")
        self.text_size_label.setToolTip("Size of the Japanese text and the English translation")
        self.text_size_box = QComboBox()
        self.text_size_box.setToolTip("Size of the Japanese text and the English translation")
        for style in TEXT_STYLES:
            self.text_size_box.addItem(style.name, style.name)
        chosen = text_style(self._saved.get("text_size"))
        self.text_size_box.setCurrentIndex(self.text_size_box.findData(chosen.name))
        reading = QHBoxLayout()
        reading.addWidget(self.furigana_box)
        reading.addWidget(self.spacing_box)
        reading.addWidget(self.english_box)
        reading.addStretch(1)
        reading.addWidget(self.text_size_label)
        reading.addWidget(self.text_size_box)
        layout.addLayout(reading)
        chrome = QHBoxLayout()
        chrome.addWidget(self.click_box)
        chrome.addWidget(self.hide_box)
        chrome.addWidget(self.dictionary_box)
        chrome.addWidget(self.history_box)
        chrome.addStretch(1)
        layout.addLayout(chrome)

        self.panel = TextPanel()
        self.panel.set_style(text_style(self.text_size_box.currentData()))
        self.text_size_box.currentIndexChanged.connect(self._on_text_size)
        layout.addWidget(self.panel, 1)
        self.dictionary = DictionaryWindow()
        self.dictionary.set_saved_deck(str(self._saved.get("anki_deck") or ""))
        self.dictionary.closed.connect(self._on_dictionary_closed)
        self.dictionary.add_requested.connect(self._on_anki_add)
        self.dictionary.deck_changed.connect(self._on_anki_deck)
        self.dictionary.decks_requested.connect(self._request_anki_decks)
        self.history = HistoryWindow()
        self.history.closed.connect(self._on_history_closed)
        self.history.folder_picked.connect(self._on_history_folder)
        self.history.set_folder(self._history_dir)
        self._fill_layouts()

        self._engine = "Starting OCR…"
        self.resize(440, 580)

    def _on_text_size(self, _index: int) -> None:
        self.panel.set_style(text_style(self.text_size_box.currentData()))
        self._refresh_panel()
        self._save()

    def _on_pause(self, _checked: bool) -> None:
        self._set_status()
        self._save()

    def _remove_menu(self) -> None:
        if not self.regions:
            return
        menu = QMenu(self)
        actions = {}
        for region in self.regions:
            actions[menu.addAction(f"Region {region.index}")] = region
        chosen = menu.exec(self.remove_button.mapToGlobal(QPoint(0, self.remove_button.height())))
        region = actions.get(chosen)
        if region is not None:
            self._remove_region(region)

    def _restore(self) -> None:
        window = self._saved.get("window")
        if isinstance(window, dict) and {"x", "y", "w", "h"} <= window.keys():
            self.setGeometry(int(window["x"]), int(window["y"]), int(window["w"]), int(window["h"]))
        else:
            screen = QGuiApplication.primaryScreen().availableGeometry()
            self.move(screen.right() - 480, screen.top() + 48)
        self.pause_button.blockSignals(True)
        self.pause_button.setChecked(bool(self._saved.get("paused", False)))
        self.pause_button.blockSignals(False)
        items = self._saved.get("regions") or []
        if items:
            for item in items:
                rel = tuple(item["rel"]) if item.get("rel") else None
                self._add_region(
                    QRect(int(item["x"]), int(item["y"]), int(item["w"]), int(item["h"])),
                    rel,
                )
        else:
            self._add_default_region()
        title = self._saved.get("bound_title") or ""
        if title:
            hwnd = win32.find_window_by_title(title)
            if hwnd and hwnd not in self._our_hwnds():
                self._bind(hwnd, keep_existing_rel=True)
        self._apply_chrome()
        self._refresh_panel()

    def _add_default_region(self) -> None:
        screen = QGuiApplication.primaryScreen().availableGeometry()
        width, height = 520, 150
        offset = 28 * len(self.regions)
        x = screen.x() + max(20, (screen.width() - width) // 2) + offset
        y = screen.y() + screen.height() - height - 180 - offset
        self._add_region(QRect(x, y, width, height), None)
        if self.bound_hwnd:
            self._write_rel(self.regions[-1])
        self._save()

    def _add_region(self, rect: QRect, rel) -> RegionFrame:
        region = RegionFrame(self._next_id, len(self.regions) + 1)
        self._next_id += 1
        region.setGeometry(rect)
        region.rel = tuple(rel) if rel else None
        region.remove_requested.connect(self._remove_region)
        region.drag_finished.connect(self._on_drag_finished)
        region.show()
        self.regions.append(region)
        self.trackers[region.region_id] = FrameTracker()
        self._renumber()
        self._apply_chrome()
        return region

    def _remove_region(self, region: RegionFrame) -> None:
        if region not in self.regions:
            return
        self.regions.remove(region)
        self.trackers.pop(region.region_id, None)
        region.close()
        region.deleteLater()
        self._renumber()
        self._refresh_panel()
        self._save()

    def _clear_regions(self) -> None:
        for region in list(self.regions):
            self.regions.remove(region)
            self.trackers.pop(region.region_id, None)
            region.close()
            region.deleteLater()
        self._refresh_panel()

    def _region_records(self) -> list[dict]:
        return [
            {
                "x": region.geometry().x(),
                "y": region.geometry().y(),
                "w": region.geometry().width(),
                "h": region.geometry().height(),
                "rel": list(region.rel) if region.rel else None,
            }
            for region in self.regions
        ]

    def _layout_record(self) -> dict:
        return {"bound_title": self.bound_title, "regions": self._region_records()}

    def _layout_dirty(self) -> bool:
        saved = self._layouts.get(self._layout_name)
        return isinstance(saved, dict) and saved != self._layout_record()

    def _fill_layouts(self) -> None:
        self.layout_box.blockSignals(True)
        self.layout_box.clear()
        for name in self._layouts:
            self.layout_box.addItem(name)
        index = self.layout_box.findText(self._layout_name) if self._layout_name else -1
        self.layout_box.setCurrentIndex(index)
        self.layout_box.blockSignals(False)
        self.delete_layout_button.setEnabled(bool(self._layout_name))

    def _select_layout(self, name: str) -> None:
        self.layout_box.blockSignals(True)
        index = self.layout_box.findText(name) if name else -1
        self.layout_box.setCurrentIndex(index)
        self.layout_box.blockSignals(False)
        self.delete_layout_button.setEnabled(bool(name) and name in self._layouts)

    def _on_layout_picked(self, index: int) -> None:
        if index < 0:
            return
        name = self.layout_box.itemText(index)
        if not name or name not in self._layouts:
            return
        if self._layout_draft:
            if not self._leave_draft():
                self._select_layout("")
                return
        if name == self._layout_name and not self._layout_dirty():
            return
        if self._layout_dirty():
            answer = QMessageBox.question(
                self,
                "Save layout",
                f'Save changes to "{self._layout_name}"?',
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No
                | QMessageBox.StandardButton.Cancel,
            )
            if answer == QMessageBox.StandardButton.Cancel:
                self._select_layout(self._layout_name)
                return
            if answer == QMessageBox.StandardButton.Yes:
                self._store_layout(self._layout_name)
                if name == self._layout_name:
                    self._select_layout(name)
                    return
        self._apply_layout(name)

    def _save_layout_as(self) -> None:
        suggested = self._layout_name or self.bound_title or ""
        name, ok = QInputDialog.getText(self, "Save layout", "Name this layout", text=suggested)
        if not ok:
            return
        name = " ".join(name.split())
        if not name:
            return
        if len(name) > 80:
            name = name[:80].rstrip()
        if name in self._layouts and name != self._layout_name:
            answer = QMessageBox.question(self, "Save layout", f'Replace the layout "{name}"?')
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._store_layout(name)
        self._fill_layouts()
        self._set_status()

    def _new_layout(self) -> None:
        if self._layout_draft:
            if not self._leave_draft():
                return
        elif self._layout_dirty():
            answer = QMessageBox.question(
                self,
                "Save layout",
                f'Save changes to "{self._layout_name}"?',
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No
                | QMessageBox.StandardButton.Cancel,
            )
            if answer == QMessageBox.StandardButton.Cancel:
                return
            if answer == QMessageBox.StandardButton.Yes:
                self._store_layout(self._layout_name)
                self._fill_layouts()
        self._start_blank_layout()

    def _leave_draft(self) -> bool:
        answer = QMessageBox.question(
            self,
            "Save layout",
            "Save this new layout?",
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No
            | QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Cancel:
            return False
        if answer == QMessageBox.StandardButton.No:
            self._layout_draft = False
            return True
        self._save_layout_as()
        return not self._layout_draft

    def _start_blank_layout(self) -> None:
        if self._picking:
            self._stop_pick()
        self._clear_regions()
        self.bound_hwnd = 0
        self.bound_title = ""
        self.bind_button.setText("Bind window")
        self._layout_name = ""
        self._layout_draft = True
        self._select_layout("")
        self._add_default_region()
        self._set_status()

    def _store_layout(self, name: str) -> None:
        self._layouts[name] = self._layout_record()
        self._layout_name = name
        self._layout_draft = False
        self.delete_layout_button.setEnabled(True)
        self._save()

    def _delete_layout(self) -> None:
        name = self._layout_name
        if not name or name not in self._layouts:
            return
        answer = QMessageBox.question(self, "Delete layout", f'Delete the layout "{name}"?')
        if answer != QMessageBox.StandardButton.Yes:
            return
        del self._layouts[name]
        self._layout_name = ""
        self._fill_layouts()
        self._save()

    def _apply_layout(self, name: str) -> None:
        record = self._layouts.get(name)
        if not isinstance(record, dict):
            return
        if self._picking:
            self._stop_pick()
        self._clear_regions()
        self.bound_hwnd = 0
        self.bound_title = ""
        self.bind_button.setText("Bind window")
        for item in record.get("regions") or []:
            rel = tuple(item["rel"]) if item.get("rel") else None
            self._add_region(
                QRect(int(item["x"]), int(item["y"]), int(item["w"]), int(item["h"])),
                rel,
            )
        self._layout_name = name
        self._layout_draft = False
        self._select_layout(name)
        title = record.get("bound_title") or ""
        if title:
            hwnd = win32.find_window_by_title(title)
            if hwnd and hwnd not in self._our_hwnds():
                self._bind(hwnd, keep_existing_rel=True)
                return
            self.bound_title = title
            shown = title if len(title) <= 42 else title[:42] + "…"
            self.status.setText(f"{shown} isn't open")
        else:
            self._set_status()
        self._refresh_panel()
        self._save()

    def _renumber(self) -> None:
        for index, region in enumerate(self.regions, 1):
            region.set_index(index)

    def _on_drag_finished(self, region: RegionFrame) -> None:
        if self.bound_hwnd:
            self._write_rel(region)
        tracker = self.trackers.get(region.region_id)
        if tracker is not None:
            tracker.reset_image()
        self._save()

    def _on_options(self) -> None:
        self._apply_chrome()
        self._refresh_panel()
        self._save()

    def _on_english(self, checked: bool) -> None:
        self.worker.want_english = checked
        self._save()
        if not checked:
            self._refresh_panel()
            return
        if self._inflight:
            self._translate_after = True
            return
        self._request_translations()

    def _on_dictionary(self, checked: bool) -> None:
        if checked:
            self._place_dictionary()
            self.dictionary.show()
            self.dictionary.raise_()
            self.dictionary.activateWindow()
            self._ensure_dict_worker()
            self._dict_signature = None
            self._refresh_panel()
        else:
            self.dictionary.hide()
        self._save()

    def _on_dictionary_closed(self) -> None:
        self.dictionary_box.blockSignals(True)
        self.dictionary_box.setChecked(False)
        self.dictionary_box.blockSignals(False)
        self._save()

    def _place_dictionary(self) -> None:
        if self._dictionary_placed:
            return
        self._dictionary_placed = True
        saved = self._saved.get("dictionary_window")
        if isinstance(saved, dict) and {"x", "y", "w", "h"} <= saved.keys():
            self.dictionary.setGeometry(int(saved["x"]), int(saved["y"]), int(saved["w"]), int(saved["h"]))
            return
        self.dictionary.resize(400, 580)
        self.dictionary.move(max(0, self.x() - 416), self.y())

    def _on_history(self, checked: bool) -> None:
        if checked:
            self._place_history()
            self.history.show()
            self.history.raise_()
            self.history.activateWindow()
        else:
            self.history.hide()
        self._save()

    def _on_history_closed(self) -> None:
        self.history_box.blockSignals(True)
        self.history_box.setChecked(False)
        self.history_box.blockSignals(False)
        self._save()

    def _on_history_folder(self, path: str) -> None:
        self._history_dir = path
        self._history_log.set_root(Path(path) if path else None)
        self._save()

    def _place_history(self) -> None:
        if self._history_placed:
            return
        self._history_placed = True
        saved = self._saved.get("history_window")
        if isinstance(saved, dict) and {"x", "y", "w", "h"} <= saved.keys():
            self.history.setGeometry(int(saved["x"]), int(saved["y"]), int(saved["w"]), int(saved["h"]))
            return
        self.history.resize(380, 580)
        screen = QGuiApplication.primaryScreen().availableGeometry()
        right = self.x() + self.width() + 16
        if right + 380 <= screen.right():
            self.history.move(right, self.y())
            return
        left = self.x() - 396
        if self.dictionary.isVisible():
            left = self.dictionary.x() - 396
        self.history.move(max(screen.x(), left), self.y())

    def _spoken(self, text: str) -> tuple[str, str, str]:
        speaker, body = split_speaker(text.strip())
        shown = f"{speaker}\n{body}" if speaker else body
        return speaker, body if speaker else text.strip(), shown

    def _history_group(self) -> str:
        return self._layout_name.strip() or self.bound_title.strip() or "General"

    def _history_region(self, region_id: int) -> str:
        for region in self.regions:
            if region.region_id == region_id:
                return f"Region {region.index}"
        return "Region"

    def _remember(self, region_id: int, text: str, english: str) -> None:
        speaker, source, shown = self._spoken(text)
        if not shown.strip():
            return
        tokens = None
        if self.furigana is not None and source.strip():
            try:
                tokens = self.furigana.tokens(source, spacing=False)
            except Exception:
                tokens = None
            if speaker and tokens is not None:
                tokens = [Token(speaker, header=True), Token("", break_line=True), *tokens]
        region = self._history_region(region_id)
        self.history.add_line(region, shown, english, tokens)
        self._history_log.add(
            self._history_group(),
            region,
            shown,
            english,
            self._log_furigana(speaker, tokens),
        )

    def _log_furigana(self, speaker: str, tokens: list[Token] | None) -> str:
        if not tokens:
            return ""
        parts: list[str] = []
        if speaker and self.furigana is not None:
            try:
                parts.append(with_readings(self.furigana.tokens(speaker, spacing=False)))
            except Exception:
                parts.append(speaker)
        elif speaker:
            parts.append(speaker)
        body = with_readings([token for token in tokens if not token.header])
        if body:
            parts.append(body)
        return "\n".join(part for part in parts if part).strip()

    def _remember_english(self, region_id: int, text: str, english: str) -> None:
        shown = self._spoken(text)[2]
        region = self._history_region(region_id)
        self.history.set_english(region, shown, english)
        self._history_log.set_english(self._history_group(), region, shown, english)

    def _ensure_dict_worker(self) -> None:
        if self._dict_worker is not None:
            return
        self._dict_worker = _DictWorker()
        self._dict_worker.status.connect(self._on_dict_status)
        self._dict_worker.page_ready.connect(self._on_dict_page)
        self._dict_worker.start()

    def _on_dict_status(self, text: str) -> None:
        if text:
            self.dictionary.show_message(text)

    def _on_dict_page(self, generation: int, page) -> None:
        if generation != self._dict_generation or page is None:
            return
        self.dictionary.show_page(page)

    def _refresh_dictionary(self, passages) -> None:
        if not self.dictionary_box.isChecked() or not self.dictionary.isVisible():
            return
        if self.furigana is None:
            self.dictionary.show_message("The tokenizer is unavailable.")
            return
        signature = tuple(
            (
                passage.sentence,
                passage.translation,
                tuple(
                    (token.surface, token.lemma, token.kana, token.pos)
                    for token in passage.tokens
                    if token.surface and not token.break_line
                ),
            )
            for passage in passages
        )
        if signature == self._dict_signature:
            return
        self._dict_signature = signature
        if not any(tokens for _sentence, _translation, tokens in signature):
            self.dictionary.show_message("Kanji from the recognized text show up here.")
            return
        self._ensure_dict_worker()
        self._dict_generation += 1
        if not self.dictionary.has_page:
            self.dictionary.show_message("Loading dictionary…")
        worker = self._dict_worker
        if worker is not None:
            worker.submit(self._dict_generation, list(passages))

    def _request_anki_decks(self) -> None:
        if self._closing:
            return
        self._ensure_anki_worker()
        worker = self._anki_worker
        if worker is not None:
            worker.submit_decks()

    def _ensure_anki_worker(self) -> None:
        if self._anki_worker is not None:
            return
        self._anki_worker = _AnkiWorker()
        self._anki_worker.decks_ready.connect(self._on_anki_decks_ready)
        self._anki_worker.add_done.connect(self._on_anki_add_done)
        self._anki_worker.start()

    def _on_anki_deck(self, _name: str) -> None:
        self._save()

    def _on_anki_add(self, gloss) -> None:
        deck = self.dictionary.current_deck()
        if not deck:
            self.dictionary.mark_failed("", gloss.written)
            self.dictionary.set_status("Choose a deck.")
            return
        self._ensure_anki_worker()
        worker = self._anki_worker
        if worker is None:
            self.dictionary.mark_failed(deck, gloss.written)
            return
        worker.submit_add(deck, gloss, anki.anki_tag(self._layout_name or self.bound_title))

    def _on_anki_decks_ready(self, result) -> None:
        if self._closing:
            return
        kind, payload = result
        if kind == "ok":
            self.dictionary.set_decks(list(payload))
            return
        if kind == "offline":
            self.dictionary.show_guide(str(payload or ""))
            return
        self.dictionary.set_status(str(payload))

    def _on_anki_add_done(self, deck: str, written: str, status: str, message: str) -> None:
        if self._closing:
            return
        if status == "added":
            self.dictionary.mark_done(deck, written, "Added")
            self.dictionary.set_status("Added.")
            return
        if status == "duplicate":
            self.dictionary.mark_done(deck, written, "Already in that deck.")
            self.dictionary.set_status("Already in that deck.")
            return
        self.dictionary.mark_failed(deck, written)
        if status == "offline":
            self.dictionary.show_guide(message)
            return
        self.dictionary.set_status(message or "Anki could not add that word.")

    def _request_translations(self) -> None:
        batch = []
        for region in self.regions:
            tracker = self.trackers[region.region_id]
            text = japanese_text(tracker.text)
            if text and not tracker.english.strip():
                batch.append((region.region_id, text))
        if not batch:
            self._refresh_panel()
            return
        self._inflight = True
        self.worker.submit_translations(batch)

    def _apply_chrome(self) -> None:
        hidden = self.hide_box.isChecked()
        click = self.click_box.isChecked() or hidden
        for region in self.regions:
            region.set_frame_hidden(hidden)
            region.set_click_through(click)

    def _toggle_bind(self) -> None:
        if self._picking:
            self._stop_pick()
            return
        if self.bound_hwnd:
            self._unbind()
            return
        self._picking = True
        self._saw_click = False
        self.bind_button.setText("Click the game window…")
        self._set_status()
        self._pick_timer.start(30)

    def _stop_pick(self) -> None:
        self._picking = False
        self._saw_click = False
        self._pick_timer.stop()
        self.bind_button.setText("Unbind" if self.bound_hwnd else "Bind window")
        self._set_status()

    def _poll_pick(self) -> None:
        if win32.key_down(0x1B):
            self._stop_pick()
            return
        if win32.key_down(0x01):
            self._saw_click = True
            return
        if not self._saw_click:
            return
        self._saw_click = False
        hwnd = win32.root_at_cursor()
        if not hwnd or hwnd in self._our_hwnds():
            return
        self._stop_pick()
        self._bind(hwnd, keep_existing_rel=False)

    def _bind(self, hwnd: int, keep_existing_rel: bool) -> None:
        self.bound_hwnd = hwnd
        self.bound_title = win32.window_title(hwnd)
        for region in self.regions:
            if not (keep_existing_rel and region.rel):
                self._write_rel(region)
        self._follow()
        self.bind_button.setText("Unbind")
        self._set_status()
        self._save()

    def _unbind(self, note: str = "") -> None:
        self.bound_hwnd = 0
        self.bound_title = ""
        for region in self.regions:
            region.rel = None
        self.bind_button.setText("Bind window")
        if note:
            self.status.setText(note)
        else:
            self._set_status()
        self._save()

    def _our_hwnds(self) -> set[int]:
        hwnds = {int(self.winId()), int(self.dictionary.winId()), int(self.history.winId())}
        for region in self.regions:
            hwnds.add(int(region.winId()))
        return hwnds

    def _write_rel(self, region: RegionFrame) -> None:
        if not self.bound_hwnd:
            region.rel = None
            return
        try:
            left, top, _right, _bottom = win32.window_rect(self.bound_hwnd)
        except OSError:
            return
        x, y, width, height = dip_rect_to_physical(region.geometry())
        region.rel = (x - left, y - top, width, height)

    def _follow(self) -> None:
        if not self.bound_hwnd:
            return
        if not win32.is_window(self.bound_hwnd):
            self._unbind("The bound window closed.")
            return
        try:
            left, top, _right, _bottom = win32.window_rect(self.bound_hwnd)
        except OSError:
            return
        for region in self.regions:
            if region.dragging or not region.rel:
                continue
            rx, ry, rw, rh = region.rel
            rect = physical_rect_to_dip(left + rx, top + ry, rw, rh)
            if region.geometry() != rect:
                region.setGeometry(rect)
                region.ensure_input_mode()

    def _tick(self) -> None:
        self._follow()
        self._ticks += 1
        if self.pause_button.isChecked() or self._inflight or self._ticks % 3:
            return
        batch = []
        for region in self.regions:
            if region.dragging:
                continue
            tracker = self.trackers[region.region_id]
            image = self._capture(region)
            if image is None:
                continue
            if tracker.wants_ocr(image):
                batch.append((region.region_id, image))
        if not batch:
            return
        self._inflight = True
        self.worker.submit(batch)

    def _capture(self, region: RegionFrame):
        if self.bound_hwnd and region.rel and not win32.is_minimized(self.bound_hwnd):
            image = grab_window(self.bound_hwnd, region.rel)
            if image is not None:
                return image
        try:
            return grab_screen(region.geometry())
        except (OSError, ValueError):
            return None

    def _on_batch(self, payload) -> None:
        if self._closing:
            self._inflight = False
            return
        results, engine = payload
        self._inflight = False
        if engine:
            self._engine = engine
        error = ""
        changed = False
        for kind, region_id, text, english, err in results:
            tracker = self.trackers.get(region_id)
            if tracker is None:
                continue
            if kind == "translate":
                if err:
                    error = err
                    continue
                source = japanese_text(tracker.text)
                if text and source == text and english != tracker.english:
                    tracker.text = source
                    tracker.english = english
                    changed = True
                    if english:
                        self._translate_failures = 0
                        self._remember_english(region_id, source, english)
                continue
            if err and not text:
                error = err
                tracker.retry_next()
                continue
            if err:
                error = err
            if text.strip():
                cleaned = japanese_text(text)
                if not cleaned:
                    continue
                text = cleaned
            if tracker.accept_text(text):
                self._translate_failures = 0
                tracker.english = english
                changed = True
                self._remember(region_id, text, english)
            elif text == tracker.text and english and english != tracker.english:
                self._translate_failures = 0
                tracker.english = english
                changed = True
                self._remember_english(region_id, text, english)
        if changed:
            self._refresh_panel()
        if error and "429" in error:
            self.status.setText("English is busy, retrying…")
        elif error:
            self.status.setText(error)
        else:
            self._set_status()
        if self._translate_after and not self._closing:
            self._translate_after = False
            self._request_translations()
        elif error and "429" in error:
            self._schedule_translate_retry()

    def _schedule_translate_retry(self) -> None:
        if self._translate_retry or self._closing:
            return
        self._translate_failures += 1
        if self._translate_failures > 4:
            self.status.setText("English is busy. It will try again on the next line.")
            return
        self._translate_retry = True
        delay = min(12000, 1500 * self._translate_failures)
        QTimer.singleShot(delay, self._retry_english)

    def _retry_english(self) -> None:
        self._translate_retry = False
        if self._closing or not self.english_box.isChecked():
            return
        if self._inflight:
            self._translate_after = True
            return
        self._request_translations()

    def _set_engine(self, text: str) -> None:
        self._engine = text
        self._set_status()

    def _set_status(self) -> None:
        parts = [self._engine or "OCR"]
        if self._picking:
            parts.append("click the game window, Esc cancels")
        elif self.bound_title:
            title = self.bound_title
            if len(title) > 42:
                title = title[:42] + "…"
            parts.append(title)
        else:
            parts.append("not bound")
        if self._layout_draft:
            parts.append("new layout")
        if self.pause_button.isChecked():
            parts.append("paused")
        self.status.setText("  ·  ".join(parts))

    def _refresh_panel(self) -> None:
        show_english = self.english_box.isChecked()
        use_ruby = self.furigana_box.isChecked() and self.furigana is not None
        spacing = self.spacing_box.isChecked() and self.furigana is not None
        want_dictionary = self.dictionary_box.isChecked() and self.dictionary.isVisible()
        multiple = len(self.regions) > 1
        sections = []
        passages = []
        for region in self.regions:
            tracker = self.trackers[region.region_id]
            text = japanese_text(tracker.text.strip())
            if not text:
                continue
            speaker, source, shown = self._spoken(text)
            tokens = None
            if self.furigana is not None and (use_ruby or spacing or want_dictionary) and source.strip():
                tokens = self.furigana.tokens(source, spacing=spacing)
                if want_dictionary:
                    passages.append(Passage(source.strip(), tracker.english.strip(), tuple(tokens)))
            display = tokens if (use_ruby or spacing) else None
            if display is not None and not use_ruby:
                for token in display:
                    token.reading = None
            if speaker and display is not None:
                display = [Token(speaker, header=True), Token("", break_line=True), *display]
            sections.append(
                (
                    f"Region {region.index}" if multiple else "",
                    shown,
                    display,
                    tracker.english.strip() if show_english else "",
                    use_ruby,
                )
            )
        self.panel.show_sections(sections)
        self._refresh_dictionary(passages)

    def _save(self) -> None:
        geometry = self.geometry()
        data = {
            "furigana": self.furigana_box.isChecked(),
            "spacing": self.spacing_box.isChecked(),
            "english": self.english_box.isChecked(),
            "paused": self.pause_button.isChecked(),
            "click_through": self.click_box.isChecked(),
            "hide_frames": self.hide_box.isChecked(),
            "dictionary": self.dictionary_box.isChecked(),
            "anki_deck": self.dictionary.current_deck(),
            "history": self.history_box.isChecked(),
            "history_dir": self._history_dir,
            "text_size": text_style(self.text_size_box.currentData()).name,
            "bound_title": self.bound_title,
            "layout": self._layout_name,
            "layout_draft": self._layout_draft,
            "layouts": self._layouts,
            "window": {
                "x": geometry.x(),
                "y": geometry.y(),
                "w": geometry.width(),
                "h": geometry.height(),
            },
            "regions": self._region_records(),
        }
        if self._dictionary_placed:
            placed = self.dictionary.geometry()
            data["dictionary_window"] = {
                "x": placed.x(),
                "y": placed.y(),
                "w": placed.width(),
                "h": placed.height(),
            }
        elif isinstance(self._saved.get("dictionary_window"), dict):
            data["dictionary_window"] = self._saved["dictionary_window"]
        if self._history_placed:
            placed = self.history.geometry()
            data["history_window"] = {
                "x": placed.x(),
                "y": placed.y(),
                "w": placed.width(),
                "h": placed.height(),
            }
        elif isinstance(self._saved.get("history_window"), dict):
            data["history_window"] = self._saved["history_window"]
        config.save(data)

    def closeEvent(self, event) -> None:
        self._closing = True
        self._timer.stop()
        self._pick_timer.stop()
        self._save()
        if self._anki_worker is not None:
            self._anki_worker.stop()
            self._anki_worker.wait(15000)
        for region in list(self.regions):
            region.close()
        self.dictionary.force_close()
        self.history.force_close()
        if self._dict_worker is not None:
            self._dict_worker.stop()
            self._dict_worker.wait(15000)
        self.worker.stop()
        self.worker.wait(15000)
        event.accept()

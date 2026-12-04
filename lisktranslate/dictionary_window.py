"""Separate window for kanji, readings, meanings, and adding a word to Anki."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices, QFont, QIcon
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from lisktranslate.anki import ADDON_CODE, ADDON_URL, ANKI_PORT
from lisktranslate.dictionary import DictionaryPage, WordGloss


class _DeckBox(QComboBox):
    opening = Signal()

    def showPopup(self) -> None:
        self.opening.emit()
        super().showPopup()


class DictionaryWindow(QWidget):
    closed = Signal()
    add_requested = Signal(object)
    deck_changed = Signal(str)
    decks_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Dictionary")
        self.setWindowFlag(Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.resize(400, 580)
        self._force_close = False
        self.has_page = False
        self._wrap_labels: list[QLabel] = []
        self._buttons: dict[str, QPushButton] = {}
        self._marked: dict[tuple[str, str], str] = {}
        self._pending: set[tuple[str, str]] = set()
        self._linked = False
        self._page: DictionaryPage | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 10)
        root.setSpacing(8)
        self.deck_row = QWidget()
        deck_layout = QHBoxLayout(self.deck_row)
        deck_layout.setContentsMargins(0, 0, 0, 0)
        deck_layout.setSpacing(8)
        deck_label = QLabel("Deck")
        deck_label.setFont(QFont("Segoe UI", 9))
        deck_label.setStyleSheet("color: #a1a1aa;")
        self.deck_box = _DeckBox()
        self.deck_box.setPlaceholderText("Choose a deck")
        self.deck_box.setToolTip("The deck in the Anki you have open")
        self.deck_box.setMinimumWidth(160)
        self.deck_box.opening.connect(self.decks_requested.emit)
        self.deck_box.currentTextChanged.connect(self._emit_deck)
        deck_layout.addWidget(deck_label)
        deck_layout.addWidget(self.deck_box, 1)
        self.deck_row.hide()
        root.addWidget(self.deck_row)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.holder = QWidget()
        self.sections = QVBoxLayout(self.holder)
        self.sections.setContentsMargins(0, 0, 0, 0)
        self.sections.setSpacing(14)
        self.sections.addStretch(1)
        self.scroll.setWidget(self.holder)
        root.addWidget(self.scroll, 1)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setFont(QFont("Segoe UI", 9))
        self.status.setStyleSheet("color: #a1a1aa;")
        self.status.hide()
        root.addWidget(self.status)
        self.guide = self._build_guide()
        self.guide.hide()
        root.addWidget(self.guide)
        self.link_button = QPushButton("Link Anki")
        self.link_button.setFont(QFont("Segoe UI", 10))
        self.link_button.setToolTip("Connect to the Anki open on this computer")
        anki_icon = Path(__file__).with_name("anki.png")
        if anki_icon.is_file():
            self.link_button.setIcon(QIcon(str(anki_icon)))
            self.link_button.setIconSize(QSize(20, 20))
        self.link_button.clicked.connect(self._on_link)
        root.addWidget(self.link_button)
        footer = QLabel("JMdict and KANJIDIC2 by the EDRDG, CC BY-SA")
        footer.setWordWrap(True)
        footer.setStyleSheet("color: #8b8d93;")
        footer.setFont(QFont("Segoe UI", 8))
        root.addWidget(footer)
        self.show_message("Kanji from the recognized text show up here.")

    def show_message(self, text: str) -> None:
        self.has_page = False
        self._page = None
        self._fill([(text, True)])

    def show_page(self, page: DictionaryPage) -> None:
        self._page = page
        if not page.words and not page.kanji:
            self._fill([("No kanji in this text.", True)])
            self.has_page = True
            return
        self.has_page = True
        self._render(page)

    def set_saved_deck(self, name: str) -> None:
        name = str(name or "")
        if not name.strip():
            return
        self._mark_linked()
        self.deck_box.blockSignals(True)
        if self.deck_box.findText(name) < 0:
            self.deck_box.addItem(name)
        self.deck_box.setCurrentText(name)
        self.deck_box.blockSignals(False)

    def set_decks(self, names: list[str]) -> None:
        self.hide_guide()
        reveal = not self._linked
        self._mark_linked()
        cleaned = [str(name) for name in names if str(name).strip()]
        existing = [self.deck_box.itemText(index) for index in range(self.deck_box.count())]
        chosen = self.current_deck()
        if existing == cleaned and (not chosen or chosen in cleaned):
            if reveal and self.has_page and self._page is not None and self._page.words:
                self._render(self._page)
            return
        self.deck_box.blockSignals(True)
        self.deck_box.clear()
        self.deck_box.addItems(cleaned)
        if chosen and chosen in cleaned:
            self.deck_box.setCurrentText(chosen)
            vanished = False
        else:
            self.deck_box.setCurrentIndex(-1)
            vanished = bool(chosen)
        self.deck_box.blockSignals(False)
        if reveal and self.has_page and self._page is not None and self._page.words:
            self._render(self._page)
        else:
            self._refresh_buttons()
        if vanished:
            self.set_status("Choose a deck.")

    def _mark_linked(self) -> None:
        self._linked = True
        self.deck_row.show()
        self.link_button.hide()
        self.link_button.setEnabled(True)
        self.link_button.setText("Link Anki")

    def _reset_link_button(self) -> None:
        if self._linked:
            return
        self.link_button.setEnabled(True)
        self.link_button.setText("Link Anki")
        self.link_button.show()

    def current_deck(self) -> str:
        if self.deck_box.currentIndex() < 0:
            return ""
        return self.deck_box.currentText()

    def set_status(self, text: str) -> None:
        self.hide_guide()
        self._reset_link_button()
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def show_guide(self, detail: str = "") -> None:
        self.guide_intro.setText(detail.strip() or f"Anki isn't answering on port {ANKI_PORT}.")
        self.status.clear()
        self.status.hide()
        self._reset_link_button()
        self.guide.show()

    def hide_guide(self) -> None:
        self.guide.hide()

    def mark_pending(self, written: str) -> None:
        self._pending.add(self._state_key(written))
        self._apply_button(written)

    def mark_done(self, deck: str, written: str, label: str) -> None:
        self._pending.discard((deck, written))
        self._marked[(deck, written)] = label
        self._apply_button(written)

    def mark_failed(self, deck: str, written: str) -> None:
        self._pending.discard((deck, written))
        self._apply_button(written)

    def _state_key(self, written: str) -> tuple[str, str]:
        return (self.current_deck(), written)

    def _button_state(self, written: str) -> tuple[str, bool]:
        key = self._state_key(written)
        if key in self._marked:
            return self._marked[key], False
        if key in self._pending:
            return "Adding…", False
        return "Add", True

    def _apply_button(self, written: str) -> None:
        button = self._buttons.get(written)
        if button is None:
            return
        label, enabled = self._button_state(written)
        button.setText(label)
        button.setEnabled(enabled)

    def _refresh_buttons(self) -> None:
        for written in list(self._buttons):
            self._apply_button(written)

    def force_close(self) -> None:
        self._force_close = True
        self.close()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._linked:
            self.decks_requested.emit()

    def _on_link(self, _checked: bool = False) -> None:
        if self._linked or not self.link_button.isEnabled():
            return
        self.link_button.setEnabled(False)
        self.link_button.setText("Linking…")
        self.decks_requested.emit()

    def closeEvent(self, event) -> None:
        if self._force_close:
            event.accept()
            return
        event.ignore()
        self.hide()
        self.closed.emit()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        width = self._text_width()
        for label in self._wrap_labels:
            label.setFixedWidth(width)

    def _text_width(self) -> int:
        viewport = self.scroll.viewport().width()
        bar = self.scroll.verticalScrollBar()
        if not bar.isVisible():
            viewport -= bar.sizeHint().width()
        return max(40, viewport - 8)

    def _emit_deck(self, text: str) -> None:
        if self.deck_box.currentIndex() < 0:
            return
        if self.status.text() == "Choose a deck.":
            self.status.clear()
            self.status.hide()
        self._refresh_buttons()
        self.deck_changed.emit(text)

    def _open_addon_page(self, _checked: bool = False) -> None:
        QDesktopServices.openUrl(QUrl(ADDON_URL))

    def _on_add(self, gloss: WordGloss) -> None:
        key = self._state_key(gloss.written)
        if key in self._pending or key in self._marked:
            return
        if not self.current_deck():
            self.decks_requested.emit()
            if not self.guide.isHidden():
                return
            self.set_status("Choose a deck.")
            return
        self.mark_pending(gloss.written)
        self.add_requested.emit(gloss)

    def _render(self, page: DictionaryPage) -> None:
        self._clear()
        width = self._text_width()
        if page.words:
            self.sections.addWidget(self._heading("Words"))
            for word in page.words:
                self.sections.addWidget(
                    self._word_block(word.written, word.reading, word.meanings, width, gloss=word)
                )
        if page.kanji:
            self.sections.addWidget(self._heading("Kanji"))
            for kanji in page.kanji:
                self.sections.addWidget(
                    self._word_block(kanji.character, kanji.readings, kanji.meanings, width, large=True)
                )
        self.sections.addStretch(1)

    def _fill(self, rows: list[tuple[str, bool]]) -> None:
        self._clear()
        for text, muted in rows:
            label = QLabel(text)
            label.setWordWrap(True)
            label.setStyleSheet("color: #8b8d93;" if muted else "color: #ececec;")
            self.sections.addWidget(label)
        self.sections.addStretch(1)

    def _heading(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setFont(QFont("Segoe UI", 9))
        label.setStyleSheet("color: #a1a1aa;")
        return label

    def _word_block(
        self,
        written: str,
        reading: str,
        meanings: str,
        width: int,
        large: bool = False,
        gloss: WordGloss | None = None,
    ) -> QWidget:
        block = QWidget()
        layout = QVBoxLayout(block)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        line = QHBoxLayout()
        line.setSpacing(10)
        head = QLabel(written)
        head.setFont(QFont("Yu Gothic UI", 16 if large else 15))
        head.setStyleSheet("color: #ececec;")
        head.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        reading_label = QLabel(reading)
        reading_label.setFont(QFont("Yu Gothic UI", 11))
        reading_label.setStyleSheet("color: #a7f3d0;")
        reading_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        reading_label.setWordWrap(True)
        # Ignore the unwrapped width so a long reading stays in the row.
        reading_label.setMinimumWidth(1)
        reading_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        line.addWidget(head, 0, Qt.AlignmentFlag.AlignTop)
        line.addWidget(reading_label, 1, Qt.AlignmentFlag.AlignTop)
        if gloss is not None and self._linked:
            line.addWidget(self._add_button(gloss), 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(line)
        meaning = QLabel(meanings)
        meaning.setWordWrap(True)
        meaning.setFont(QFont("Segoe UI", 11))
        meaning.setStyleSheet("color: #d6d6da;")
        meaning.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        meaning.setFixedWidth(width)
        self._wrap_labels.append(meaning)
        layout.addWidget(meaning)
        return block

    def _add_button(self, gloss: WordGloss) -> QPushButton:
        label, enabled = self._button_state(gloss.written)
        button = QPushButton(label)
        button.setFont(QFont("Segoe UI", 9))
        button.setEnabled(enabled)
        button.setToolTip("Add this word to the chosen Anki deck")
        button.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        button.clicked.connect(lambda _checked=False, item=gloss: self._on_add(item))
        self._buttons[gloss.written] = button
        return button

    def _build_guide(self) -> QWidget:
        guide = QWidget()
        layout = QVBoxLayout(guide)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.guide_intro = QLabel(f"Anki isn't answering on port {ANKI_PORT}.")
        self.guide_intro.setWordWrap(True)
        self.guide_intro.setFont(QFont("Segoe UI", 10))
        self.guide_intro.setStyleSheet("color: #ececec;")
        layout.addWidget(self.guide_intro)
        for text in (
            "Open Anki.",
            "In Anki: Tools, Add-ons, Get Add-ons.",
            "Paste this code:",
        ):
            label = QLabel(text)
            label.setWordWrap(True)
            label.setFont(QFont("Segoe UI", 10))
            label.setStyleSheet("color: #c6c6cb;")
            layout.addWidget(label)
        code = QLabel(ADDON_CODE)
        code.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        code.setFont(QFont("Consolas", 14))
        code.setStyleSheet("color: #ececec;")
        code.setToolTip("Select this code and copy it into Anki")
        layout.addWidget(code)
        restart = QLabel("Restart Anki, then try again.")
        restart.setWordWrap(True)
        restart.setFont(QFont("Segoe UI", 10))
        restart.setStyleSheet("color: #c6c6cb;")
        layout.addWidget(restart)
        button = QPushButton("Open the add-on page")
        button.setFont(QFont("Segoe UI", 9))
        button.clicked.connect(self._open_addon_page)
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
        return guide

    def _clear(self) -> None:
        self._buttons.clear()
        self._wrap_labels.clear()
        while self.sections.count():
            item = self.sections.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            nested = item.layout()
            if nested is not None:
                self._clear_layout(nested)

    def _clear_layout(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

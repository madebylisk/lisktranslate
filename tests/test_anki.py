import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from lisktranslate.anki import (
    ADDON_CODE,
    ADDON_URL,
    AnkiError,
    add_word,
    anki_tag,
    deck_names,
    listener_notice,
    note_fields,
    retarget_addon,
)
from lisktranslate.dictionary import DictionaryPage, KanjiGloss, WordGloss
from lisktranslate.dictionary_window import DictionaryWindow

_FIELDS = ["Word", "Reading", "Meaning", "Sentence", "Translation"]


def _ready(payload):
    action = payload["action"]
    if action == "modelNames":
        return {"result": ["LiskTranslate"], "error": None}
    if action == "modelFieldNames":
        return {"result": list(_FIELDS), "error": None}
    raise AssertionError(action)


class AnkiTests(unittest.TestCase):
    def test_add_note_sends_escaped_fields_and_bolds_the_word(self):
        sent = []

        def post(payload):
            sent.append(payload)
            if payload["action"] == "addNote":
                return {"result": 7, "error": None}
            return _ready(payload)

        gloss = WordGloss("今日", "きょう", "a < b & c", "今日は晴れ。\nね", "It's sunny.")
        self.assertEqual(add_word("Mining", gloss, extra_tag="My Game", post=post), "added")
        note = sent[-1]["params"]["note"]
        self.assertEqual(note["deckName"], "Mining")
        self.assertEqual(note["modelName"], "LiskTranslate")
        self.assertEqual(note["fields"]["Word"], "今日")
        self.assertEqual(note["fields"]["Reading"], "きょう")
        self.assertEqual(note["fields"]["Meaning"], "a &lt; b &amp; c")
        self.assertEqual(note["fields"]["Sentence"], "<b>今日</b>は晴れ。<br>ね")
        self.assertEqual(note["fields"]["Translation"], "It's sunny.")
        self.assertEqual(note["tags"], ["lisktranslate", "My_Game"])
        self.assertFalse(note["options"]["allowDuplicate"])
        self.assertEqual(note["options"]["duplicateScope"], "deck")
        self.assertEqual(note["options"]["duplicateScopeOptions"]["deckName"], "Mining")
        self.assertEqual(anki_tag('Say "hi"'), "Say_hi")

    def test_sentence_without_the_word_is_only_escaped(self):
        fields = note_fields(WordGloss("食べる", "たべる", "to eat", "食べた。", ""))
        self.assertEqual(fields["Sentence"], "食べた。")
        self.assertNotIn("<b>", fields["Sentence"])

    def test_duplicate_note_is_reported(self):
        def post(payload):
            if payload["action"] == "addNote":
                return {"result": None, "error": "cannot create note because it is a duplicate"}
            return _ready(payload)

        gloss = WordGloss("今日", "きょう", "today", "今日は晴れ。", "")
        self.assertEqual(add_word("Mining", gloss, post=post), "duplicate")

    def test_connection_failure_points_at_the_add_on(self):
        def post(_payload):
            raise urllib.error.URLError("connection refused")

        with self.assertRaises(AnkiError) as caught:
            deck_names(post=post)
        text = str(caught.exception)
        self.assertIn(ADDON_CODE, text)
        self.assertIn(ADDON_URL, text)
        self.assertIn("8766", text)
        self.assertTrue(caught.exception.offline)

    def test_listener_notice_names_the_program_on_ankis_port(self):
        notice = listener_notice("<html><title>Icewake Art Desk</title></html>")
        self.assertIn("Icewake Art Desk", notice)
        self.assertIn("Close that program", notice)
        self.assertIn("Another program", listener_notice(""))
        self.assertIn("update the AnkiConnect add-on", listener_notice("AnkiConnect v.6"))

    def test_addon_config_moves_off_the_busy_port(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "meta.json"
            path.write_text(
                json.dumps({"disabled": False, "config": {"webBindPort": 8765, "apiKey": None}}),
                encoding="utf-8",
            )
            previous = os.environ.get("LISKTRANSLATE_ANKI_ADDON")
            os.environ["LISKTRANSLATE_ANKI_ADDON"] = str(path)
            try:
                self.assertTrue(retarget_addon(8766))
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(saved["config"]["webBindPort"], 8766)
                self.assertIsNone(saved["config"]["apiKey"])
                self.assertFalse(saved["disabled"])
                self.assertFalse(retarget_addon(8766))
            finally:
                if previous is None:
                    os.environ.pop("LISKTRANSLATE_ANKI_ADDON", None)
                else:
                    os.environ["LISKTRANSLATE_ANKI_ADDON"] = previous

    def test_existing_model_with_different_fields_is_reported(self):
        def post(payload):
            action = payload["action"]
            if action == "modelNames":
                return {"result": ["LiskTranslate"], "error": None}
            if action == "modelFieldNames":
                return {"result": ["Front", "Back"], "error": None}
            raise AssertionError(action)

        with self.assertRaises(AnkiError) as caught:
            deck_names(post=post)
        self.assertIn("Word", str(caught.exception))
        self.assertIn("Reading", str(caught.exception))
        self.assertIn("Sentence", str(caught.exception))
        self.assertFalse(caught.exception.offline)

    def test_missing_model_is_created_with_the_five_fields(self):
        seen = []

        def post(payload):
            seen.append(payload)
            action = payload["action"]
            if action == "modelNames":
                return {"result": [], "error": None}
            if action == "createModel":
                return {"result": 1, "error": None}
            if action == "deckNames":
                return {"result": ["Japanese"], "error": None}
            raise AssertionError(action)

        self.assertEqual(deck_names(post=post), ["Japanese"])
        created = next(item for item in seen if item["action"] == "createModel")
        self.assertEqual(created["params"]["inOrderFields"], _FIELDS)
        self.assertEqual(created["params"]["modelName"], "LiskTranslate")
        front = created["params"]["cardTemplates"][0]["Front"]
        back = created["params"]["cardTemplates"][0]["Back"]
        self.assertEqual(front, "{{Sentence}}")
        for field in ("Word", "Reading", "Meaning", "Translation"):
            self.assertIn("{{" + field + "}}", back)


class DictionaryAnkiTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.window = DictionaryWindow()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.show()

    def tearDown(self):
        self.window.force_close()

    def test_add_button_sends_the_word_and_stays_added(self):
        word = WordGloss("今日", "きょう", "today", "今日は晴れ。", "It is sunny.")
        self.window.set_saved_deck("Mining")
        self.window.show_page(DictionaryPage((word,), (KanjiGloss("今", "いま", "now"),)))
        self.assertTrue(self.window.link_button.isHidden())
        self.assertFalse(self.window.deck_row.isHidden())
        button = self._button("Add")
        added = []
        self.window.add_requested.connect(added.append)
        button.click()
        self.assertEqual([item.written for item in added], ["今日"])
        self.assertEqual(button.text(), "Adding…")
        self.assertFalse(button.isEnabled())
        self.window.mark_done("Mining", "今日", "Added")
        self.assertEqual(button.text(), "Added")
        self.window.show_page(DictionaryPage((word,), ()))
        again = self._button("Added")
        self.assertFalse(again.isEnabled())
        self.window.set_decks(["Mining", "Other"])
        self.window.deck_box.setCurrentText("Other")
        self._button("Add")
        self.window.deck_box.setCurrentText("Mining")
        self._button("Added")

    def test_link_reveals_the_deck_and_add_buttons(self):
        word = WordGloss("今日", "きょう", "today", "今日は晴れ。", "")
        self.window.show_page(DictionaryPage((word,), ()))
        self.assertTrue(self.window.deck_row.isHidden())
        self.assertFalse(self.window.link_button.isHidden())
        self.assertFalse(self.window.link_button.icon().isNull())
        self.assertEqual(
            [button for button in self.window.findChildren(QPushButton) if button.text() == "Add"],
            [],
        )
        requested = []
        added = []
        self.window.decks_requested.connect(lambda: requested.append(True))
        self.window.add_requested.connect(added.append)
        self._button("Link Anki").click()
        self.assertEqual(requested, [True])
        self.assertEqual(self.window.link_button.text(), "Linking…")
        self.assertFalse(self.window.link_button.isEnabled())
        self.window.show_guide()
        self.assertEqual(self.window.link_button.text(), "Link Anki")
        self.assertTrue(self.window.link_button.isEnabled())
        self.window.set_decks(["Mining"])
        self.assertTrue(self.window.link_button.isHidden())
        self.assertFalse(self.window.deck_row.isHidden())
        self.assertEqual(self.window.deck_box.currentIndex(), -1)
        self._button("Add").click()
        self.assertEqual(added, [])
        self.assertEqual(self.window.status.text(), "Choose a deck.")

    def test_offline_guide_shows_the_add_on_steps(self):
        self.window.show_guide()
        self.assertFalse(self.window.guide.isHidden())
        self.assertTrue(self.window.status.isHidden())
        labels = [label.text() for label in self.window.findChildren(QLabel)]
        self.assertIn(ADDON_CODE, labels)
        self.assertTrue(any("Get Add-ons" in text for text in labels))
        self.assertTrue(any("Restart Anki" in text for text in labels))
        self._button("Open the add-on page")
        code = next(label for label in self.window.findChildren(QLabel) if label.text() == ADDON_CODE)
        self.assertTrue(code.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse)
        self.window.show_guide("Icewake Art Desk is using Anki's port, so AnkiConnect can't listen there. Close that program, then:")
        self.assertIn("Icewake Art Desk", self.window.guide_intro.text())
        self.assertTrue(any("Get Add-ons" in label.text() for label in self.window.findChildren(QLabel)))
        self.window.show_guide()
        self.assertEqual(self.window.guide_intro.text(), "Anki isn't answering on port 8766.")

    def _button(self, text: str) -> QPushButton:
        matches = [button for button in self.window.findChildren(QPushButton) if button.text() == text]
        self.assertEqual(len(matches), 1)
        return matches[0]


if __name__ == "__main__":
    unittest.main()

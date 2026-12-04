"""Send dictionary words to the Anki running on this PC."""

from __future__ import annotations

import html
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

ANKI_PORT = 8766
_LEGACY_PORT = 8765
ADDON_CODE = "2055492159"
ADDON_URL = "https://ankiweb.net/shared/info/2055492159"
MODEL_NAME = "LiskTranslate"
FIELDS = ("Word", "Reading", "Meaning", "Sentence", "Translation")
OFFLINE_MESSAGE = (
    f"Anki isn't answering on port {ANKI_PORT}. Open Anki. In Anki, choose Tools, Add-ons, Get Add-ons, "
    f"and paste the code {ADDON_CODE}. Then restart Anki. AnkiConnect uses port {ANKI_PORT}. {ADDON_URL}"
)
_TIMEOUT = 2
_port = ANKI_PORT


class AnkiError(Exception):
    def __init__(self, message: str, *, offline: bool = False, detail: str = "") -> None:
        super().__init__(message)
        self.offline = offline
        self.detail = detail


def _endpoint(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def _addon_configs() -> list[Path]:
    override = os.environ.get("LISKTRANSLATE_ANKI_ADDON")
    if override:
        return [Path(override)]
    root = os.environ.get("APPDATA")
    if not root:
        return []
    folder = Path(root) / "Anki2" / "addons21" / ADDON_CODE
    return [folder / "meta.json", folder / "config.json"]


def retarget_addon(port: int = ANKI_PORT) -> bool:
    """Point an installed AnkiConnect add-on at this app's port."""
    changed = False
    for path in _addon_configs():
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        if isinstance(data.get("config"), dict):
            target = data["config"]
        elif "webBindPort" in data or "webBindAddress" in data:
            target = data
        else:
            continue
        if target.get("webBindPort") == port:
            continue
        target["webBindPort"] = port
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        changed = True
    return changed


def listener_notice(page: str) -> str:
    """Why the port did not answer as AnkiConnect."""
    text = page or ""
    if "ankiconnect" in text.lower():
        return "AnkiConnect didn't accept the request. Restart Anki. If this keeps happening, update the AnkiConnect add-on."
    match = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
    title = ""
    if match:
        title = re.sub(r"<[^>]+>", "", match.group(1))
        title = re.sub(r"\s+", " ", title).strip()
        if title.lower() in {"404", "not found", "error", "untitled"}:
            title = ""
        title = title[:80]
    if title:
        return f"{title} is using Anki's port, so AnkiConnect can't listen there. Close that program, then:"
    return "Another program is using Anki's port, so AnkiConnect can't listen there. Close that program, then:"


def html_text(text: str) -> str:
    return html.escape(text or "", quote=False).replace("\r\n", "\n").replace("\n", "<br>")


def sentence_html(sentence: str, written: str) -> str:
    sentence = sentence or ""
    written = written or ""
    if not written:
        return html_text(sentence)
    start = sentence.find(written)
    if start < 0:
        return html_text(sentence)
    end = start + len(written)
    return html_text(sentence[:start]) + "<b>" + html_text(sentence[start:end]) + "</b>" + html_text(sentence[end:])


def note_fields(gloss) -> dict[str, str]:
    written = getattr(gloss, "written", "") or ""
    return {
        "Word": html_text(written),
        "Reading": html_text(getattr(gloss, "reading", "") or ""),
        "Meaning": html_text(getattr(gloss, "meanings", "") or ""),
        "Sentence": sentence_html(getattr(gloss, "sentence", "") or "", written),
        "Translation": html_text(getattr(gloss, "translation", "") or ""),
    }


def anki_tag(text: str) -> str:
    cleaned: list[str] = []
    for ch in (text or "").strip():
        if ch.isspace():
            if cleaned and cleaned[-1] != "_":
                cleaned.append("_")
            continue
        if ch in {'"', "'"} or ord(ch) < 32:
            continue
        cleaned.append(ch)
    return "".join(cleaned).strip("_")


def note_tags(extra: str = "") -> list[str]:
    tags = ["lisktranslate"]
    extra_tag = anki_tag(extra)
    if extra_tag and extra_tag not in tags:
        tags.append(extra_tag)
    return tags


def note_payload(deck: str, gloss, extra_tag: str = "") -> dict:
    return {
        "deckName": deck,
        "modelName": MODEL_NAME,
        "fields": note_fields(gloss),
        "options": {
            "allowDuplicate": False,
            "duplicateScope": "deck",
            "duplicateScopeOptions": {
                "deckName": deck,
                "checkChildren": False,
                "checkAllModels": False,
            },
        },
        "tags": note_tags(extra_tag),
    }


def invoke(action: str, params: dict | None = None, *, post=None):
    sender = post or _http_post
    body = {"action": action, "version": 6, "params": params or {}}
    try:
        parsed = sender(body)
    except AnkiError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise AnkiError(OFFLINE_MESSAGE, offline=True) from exc
    if not isinstance(parsed, dict):
        raise AnkiError("Anki sent a response that could not be read.")
    error = parsed.get("error")
    if error:
        raise AnkiError(str(error))
    return parsed.get("result")


def deck_names(*, post=None) -> list[str]:
    ensure_model(post=post)
    result = invoke("deckNames", post=post) or []
    return [str(name) for name in result]


def add_word(deck: str, gloss, *, extra_tag: str = "", post=None) -> str:
    if not str(deck or "").strip():
        raise AnkiError("Choose a deck.")
    ensure_model(post=post)
    try:
        invoke("addNote", {"note": note_payload(deck, gloss, extra_tag)}, post=post)
    except AnkiError as exc:
        if exc.offline or "duplicate" not in str(exc).lower():
            raise
        return "duplicate"
    return "added"


def ensure_model(*, post=None) -> None:
    names = list(invoke("modelNames", post=post) or [])
    if MODEL_NAME not in names:
        try:
            invoke("createModel", _model_params(), post=post)
        except AnkiError as exc:
            if exc.offline:
                raise
            names = list(invoke("modelNames", post=post) or [])
            if MODEL_NAME not in names:
                raise
        else:
            return
    fields = list(invoke("modelFieldNames", {"modelName": MODEL_NAME}, post=post) or [])
    missing = [name for name in FIELDS if name not in fields]
    if missing:
        raise AnkiError(
            "The LiskTranslate note type is missing "
            + ", ".join(missing)
            + ". In Anki, add those fields or rename that note type."
        )


def _model_params() -> dict:
    return {
        "modelName": MODEL_NAME,
        "inOrderFields": list(FIELDS),
        "css": (
            '.card { font-family: "Yu Gothic UI", "Segoe UI", sans-serif; font-size: 22px;'
            " text-align: center; color: black; background-color: white; }"
            " .reading { color: #1f7a4d; }"
        ),
        "isCloze": False,
        "cardTemplates": [
            {
                "Name": "Recognition",
                "Front": "{{Sentence}}",
                "Back": (
                    '{{FrontSide}}<hr id=answer><div class="word">{{Word}}</div>'
                    '<div class="reading">{{Reading}}</div><div>{{Meaning}}</div><br>{{Translation}}'
                ),
            }
        ],
    }


def _http_post(payload: dict) -> dict:
    global _port
    order = [_port]
    for port in (ANKI_PORT, _LEGACY_PORT):
        if port not in order:
            order.append(port)
    failures: list[tuple[int, AnkiError]] = []
    for port in order:
        try:
            parsed = _post_once(port, payload)
        except AnkiError as exc:
            if not exc.offline:
                raise
            failures.append((port, exc))
            continue
        _port = port
        return parsed
    if retarget_addon(ANKI_PORT):
        notice = f"Restart Anki. AnkiConnect is set to port {ANKI_PORT}."
        raise AnkiError(notice, offline=True, detail=notice)
    for port, exc in failures:
        if port == ANKI_PORT and exc.detail:
            raise exc
    raise AnkiError(OFFLINE_MESSAGE, offline=True)


def _post_once(port: int, payload: dict) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        _endpoint(port),
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            notice = listener_notice(_peek_listener(port))
            raise AnkiError(notice, offline=True, detail=notice) from exc
        raise AnkiError(f"Anki returned an error ({exc.code}).") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise AnkiError(OFFLINE_MESSAGE, offline=True) from exc
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AnkiError("Anki sent a response that could not be read.") from exc
    if not isinstance(parsed, dict):
        raise AnkiError("Anki sent a response that could not be read.")
    return parsed


def _peek_listener(port: int) -> str:
    request = urllib.request.Request(_endpoint(port), method="GET")
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:
            return response.read(8192).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        try:
            return exc.read(8192).decode("utf-8", errors="replace")
        except Exception:
            return ""
    except Exception:
        return ""

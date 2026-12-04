# LiskTranslate

A small Windows app that reads on-screen text. Draw a region, and the text shows up with furigana. It does not run LunaTranslator.

When the line changes, the region reads it again.

![A region drawn over Japanese dialogue. LiskTranslate shows that line with furigana and an English translation.](docs/reading.gif)

The dictionary lists the words in that line. History keeps the lines from this session.

![The dictionary window listing 今日, 天気, 散歩, and 行く, each with a reading and a meaning.](docs/dictionary.png)

![The history window with three lines from this session, furigana over the kanji and English under each line.](docs/history.png)

OCR uses the Snipping Tool engine already installed with Windows 11 (`oneocr.dll`). If that engine cannot load, the app falls back to Windows OCR.

## Download

Windows builds are attached to [Releases](https://github.com/madebylisk/lisktranslate/releases). Download `LiskTranslate-windows.zip`, unzip it, and run `LiskTranslate.exe`. No Python install.

Snipping Tool needs to be installed. The offline dictionary downloads the first time a word is looked up.

## Run

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -e .
lisktranslate
```

## Use

- Right-click a box, or use **Remove**, to delete a region. **Remove** still works when the frames are hidden.
- **Bind window** then click the game. The boxes follow that window. Click **Unbind** to stop. Esc cancels the click.
- **New** clears the boxes and starts a layout that is not saved yet. The layout you had open stays as it was. **Save** keeps the current boxes under a name. Pick a name from **Layout** to switch games. **Delete** removes that saved layout and leaves the boxes where they are.
- **Pause** stops recognition.
- **Furigana** shows kana above kanji. The text in the window can be selected.
- **Click through** lets the mouse reach the game. **Hide frames** does that and hides the boxes. Turn them off from this window.
- **History** opens a window of this session's lines, with furigana and the English under each line. Each region has its own tab. **Choose folder** saves that history by game, month, and day, one text file per region. Kanji in those files keep their readings, like 今日（きょう）.
- **Dictionary** lists words from the recognized text. **Link Anki** connects to the Anki open on this computer. If AnkiConnect is not installed, in Anki choose Tools, Add-ons, Get Add-ons, paste `2055492159`, and restart Anki. It talks to AnkiConnect on port 8766. The add-on page is https://ankiweb.net/shared/info/2055492159. Pick a deck, then **Add** sends the word, its reading, the meaning, the sentence, and the English line.

Regions are saved in `%APPDATA%\lisktranslate\config.json`. The OCR files are copied once to `%LOCALAPPDATA%\lisktranslate\oneocr`.

The Windows OCR fallback needs the Japanese OCR language pack. OneOCR does not.

## Build the Windows zip

With the virtualenv from **Run** already installed:

```powershell
.\scripts\build.ps1
```

That writes `dist\LiskTranslate-windows.zip`. Publish it with:

```powershell
gh release create v0.1.0 dist/LiskTranslate-windows.zip --title "v0.1.0" --notes "Windows build."
```

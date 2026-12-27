# Annotated interface docs

The interface guide (`docs/wiki/Interface-*.md` and
`docs/help/src/interface*.html`) is generated from the data and raw screenshots
stored in this directory.

## Files

- `ui_docs_data.py` — descriptions of every annotated control (`DESC`), note
  boxes (`EXTRAS`), screen definitions with callout coordinates (`SCREENS`),
  page titles and the platform differences table.
- `annotate_ui_docs.py` — draws the numbered green badges (`PySide6`/`QPainter`)
  on the raw screenshots:
  `docs/screenshots/raw/wpf_*.png` → `docs/screenshots/*.png` and
  `docs/help/src/img/*.png`.
- `build_ui_docs.py` — runs annotation and writes the wiki pages
  (`Interface-Guide.md`, `Interface-Client.md`, `Interface-Server.md`) and help
  pages (`interface.html`, `interface-client.html`, `interface-server.html`).
- `annotate_detection_shots.py` — builds the annotated screenshots and flow
  diagram for the signal-detection methodology page
  (`docs/screenshots/detection-*.png` and `docs/help/src/img/`). Requires
  Pillow:
  `python tools/ui_docs/annotate_detection_shots.py`.

The guide is unified: the annotated screenshots are from Windows (WPF client
and WPF server GUI), because the Linux Qt client/server GUI have the same tabs,
fields, buttons and dialogs. Platform differences are listed on the overview
page (`DIFFERENCES` in `ui_docs_data.py`).

## Rebuilding

From the repository root, with PySide6 installed:

```powershell
python tools/ui_docs/build_ui_docs.py
python tools/build_docs.py            # rebuild site + PDF + CHM
```

Or with the Qt helper virtualenv used for rendering:

```powershell
& C:\Users\Max\AppData\Local\Temp\opencode\qtvenv\Scripts\python.exe tools\ui_docs\build_ui_docs.py
```

`--no-annotate` skips drawing badges and only regenerates the Markdown/HTML
pages (useful when only descriptions change).

## Updating screenshots

1. Capture a new raw PNG into `docs/screenshots/raw/` (for example
   `wpf_client_scanner.png`, 1920×1042).
2. Update or add the screen entry in `SCREENS` and, if needed, adjust the
   `(number, desc_key, x, y)` coordinates and text in `DESC`.
3. Run `build_ui_docs.py` and review the rendered page in `docs/help/site/`
   after rebuilding the site.

Coordinates are in raw-image pixels. The badge is drawn slightly above-left of
the anchor with a short leader line so the number does not cover label text.

## Automated capture scripts (Windows)

The actual screen capture helper scripts live outside the repo in the working
environment (`C:\Users\Max\AppData\Local\Temp\opencode\capture_tabs.ps1`,
`capture_wpf_livefilter2.ps1`, `capture_taskmgr2.ps1`,
`render_qt_update_reinstall.py`, etc.). They use UI Automation / P/Invoke
`PrintWindow` for WPF windows and offscreen Qt (`QT_QPA_PLATFORM=offscreen`) for
Qt screens.

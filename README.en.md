[中文](README.md) | English

# VeilPDF

![VeilPDF](assets/logo.png)

**A Windows desktop app. Draw a box over what should stay hidden, cover it, and save a new file. The original is left untouched.**

Contracts, résumés, invoices, supporting documents — cover names, phone numbers, and addresses before you send them.

## How is this different from drawing a black bar?

Many tools only lay a black rectangle on the page. Copy the text, and what sits underneath is still there.
VeilPDF handles it like this:

- **A text page only changes inside your box**: text outside the box stays as it is — sharp and selectable. The page is not turned into an image.
- **Pages you did not cover are written as they are**: with no form, the page is not recompressed and does not lose quality. If that page has a form, the fields become text.
- **A scanned page is redrawn to match the screen**: what you see is what you get.
- **Export writes a new file**. The PDF you have open is not changed.

## After it is covered, can the content still be copied?

> **Text a box covers cannot be copied or searched in the exported file — whichever cover style you choose.**
> The original file never changes.

- **Text pages**: characters fully covered, or cut by the edge of a box, are removed from the text layer of the exported file.
  Where a character is split by the box edge, the visible strokes stay as graphics: you can see them, but you cannot select them. Text the box never touches stays selectable.
- **Scanned pages**: the whole page is redrawn as an image, so the text cannot be selected.
- **Forms**: every form field in the file (text boxes and checkboxes) is turned into ordinary text and fixed in place. It can no longer be filled in. Characters the box covers are removed. Characters it misses stay visible and can still be copied.

The style only changes whether the eye can still make it out. It does not change whether the text layer was removed:

- **Black bar / white bar**: a solid fill. Visually unreadable.
- **Mosaic / blur**: the picture is broken up and the layout still reads as a page, but the outline may still be recognizable by eye.

## How to use it

1. Open a PDF.
2. Drag out an area on the page and choose a cover style (mosaic / blur / black bar / white bar). Each area’s style and extent is adjusted on its own.
3. Or search for a name, a phone number, or an address. Each hit becomes a cover.
4. The same content in the same place on other pages? Copy the cover across.
5. Export a new file.

## Features

| | |
|---|---|
| Four cover styles | Mosaic / blur / black bar / white bar. Each one can be adjusted on its own. |
| Find text, then cover it | No need to hunt by eye. A hit becomes a cover. |
| Copy a cover to other pages | The same position, done in one step. |
| Partial processing | A text page redraws only the covered area; the rest stays sharp. A scanned page is redrawn in full. |
| Runs on this computer | The file stays local. It is not uploaded. |
| Open source | MIT. You can change it and package it yourself. |

## Install

**Use it directly**: download the packaged Windows app from [Releases](../../releases) and double-click it.

**Run from source** (Python 3.10 or newer):

```powershell
python -m pip install -r requirements.txt
python veilpdf.py
```

On Windows you can also double-click `run.bat`. If the dependencies are not installed yet, it installs them first, then starts the app.

## Known limits

Before you process an important file, look through the exported result once.

- **Encrypted PDFs**: opening one asks for a password. The right password lets you continue. A wrong password, or none at all, leaves the file unopened.
- **Comments**: comments are kept. A comment that sits on a box is drawn on top of the cover.
- **Windows**: developed on Windows 11. A packaged build may be flagged by antivirus software.
- **Scanned pages are redrawn in full**: that page becomes an image. Resolution is at most 300 DPI, written as JPEG quality 92. A very large page drops the resolution further, so the image does not grow too big.
- **Mosaic / blur**: these only break up the picture. They do not guarantee the content is visually unrecoverable. When it has to be unreadable, use a black bar or a white bar.

## License

This project is licensed under the [MIT License](LICENSE).

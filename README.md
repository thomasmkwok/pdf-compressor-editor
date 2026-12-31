# PDF Compressor & Editor

A free Windows desktop app that makes PDFs and images smaller so they fit under
an upload limit (e.g. "max 2 MB" on a job portal, a journal submission system or
an email attachment). It can also combine, reorder and rotate PDF pages, and turn
photos into PDFs.

Everything runs on your own computer. No account, no internet connection and no
installation is needed, and your files are never uploaded anywhere.

## Disclaimer

Most of this code was written with the help of **Claude Opus 5.5**, an AI model
made by [Anthropic](https://www.anthropic.com/). It has been tested, but it may
still contain bugs.

**Use at your own risk.** Always keep a copy of your original files, and check
the output before you rely on it, especially for important documents. The software
is provided "as is", without any warranty (see sections 15–16 of the [LICENSE](LICENSE)).

## Download and run

1. Go to the [Releases](../../releases) page and download `PDFCompressorEditor.exe`.
2. Double-click it. That's it, there is nothing to install.

> **Windows SmartScreen warning?** Because the app is new and not code-signed,
> Windows may say *"Windows protected your PC"*. Click **More info → Run anyway**.
> If you prefer, you can [run it from the source code](#run-from-source) instead.

The first start can take a few seconds while the app unpacks itself.

## How to use it

The app has three tabs.

### 1. Compress: shrink a file to a target size

Works with **PDF, JPEG, PNG and TIFF** files.

1. Click **Browse...** next to *Input file* and pick your file.
2. The *Save as* box is filled in for you (`yourfile_compressed.pdf`). Change it if you like.
3. Enter the **Target size**, e.g. `2` `MB`.
4. Optional: tick **Convert to grayscale** for an even smaller file.
5. Click **Compress**. When it's done, you can open the folder containing the result.

What to expect:

- The result is always **a bit under** your target (about 93–97% of it), so it
  will pass the upload limit. For a 4 MB target you'll get roughly 3.7–3.9 MB.
- The app keeps as much quality as possible. It first lowers image quality
  slightly, and only shrinks the image resolution if that isn't enough.
- In PDFs, only the pictures and scans are compressed. **Text and line drawings
  stay perfectly sharp.**
- If the file is already smaller than the target, it is just copied.
- If the target is impossible to reach (for example, 50 KB for a 200-page scan),
  the smallest possible version is saved and you'll get a warning.
- Your original file is never changed.

### 2. PDF Editor: combine, reorder, rotate, delete pages

1. Click **Add files...** and pick one or more PDFs and/or images (JPEG, PNG, TIFF).
   All their pages appear in one list. Password-protected PDFs ask for the password.
2. Click a page to preview it.
3. **Drag** pages to reorder them, or use **Move up / Move down**.
4. Use **Rotate ⟲ / ⟳** or **Remove** (or the Delete key) on the selected pages.
   Ctrl-click or Shift-click selects several pages; Ctrl+A selects all.
5. Click **Save as PDF...** to write the pages, in the order shown, to a new PDF.

### 3. Convert to PDF: turn images into a PDF

1. Click **Add images...**. Supported: JPEG, PNG, TIFF (including multi-page),
   BMP, GIF, WEBP, HEIC/HEIF (iPhone photos), AVIF, JPEG 2000, ICO, TGA, PPM, PCX, PSD.
2. Put them in order with **Move up / Move down**.
3. Choose:
   - **Combine all into one PDF**, or **One PDF per image** (existing files are
     never overwritten; `name (2).pdf` is used instead).
   - **Page size**: *Same as image*, *A4* or *Letter* (the image is fitted and
     centered; portrait/landscape follows the image). Optional margin.
4. Click **Convert to PDF...**.

JPEG photos are placed in the PDF unchanged, with no quality loss, and phone photos
appear the right way up.

## FAQ

**Is it safe for confidential documents?**
Yes. The app works entirely offline. Nothing is sent over the internet.

**Why is my result much smaller than the target?**
The app never adds data just to fill the target. If the best-quality version is
already small, you get that, and the app tells you so.

**Why didn't my PDF get smaller?**
A PDF that is mostly text (no photos or scans) is usually already compact, so
there's little to compress.

**Does it work on macOS or Linux?**
The ready-made `.exe` is Windows-only, but the Python source runs anywhere
Python and Tk are available (see below). The "open containing folder" button
is Windows-only.

## Run from source

Requires Python 3.10+.

```
pip install -r requirements.txt
python gui.py
```

The compressor also works from the command line:

```
python compressor.py input.pdf output.pdf 2000000          # target in bytes
python compressor.py photo.jpg small.jpg 500000 --gray
```

### Build the .exe yourself

```
pip install -r requirements.txt pyinstaller
pyinstaller --onefile --windowed --name PDFCompressorEditor gui.py
```

The exe is written to `dist\PDFCompressorEditor.exe`.

### Test the compressor in Docker (optional)

```
docker build -t pdf-compressor-dev .
docker run --rm -v "%cd%:/data" pdf-compressor-dev /data/in.pdf /data/out.pdf 500000
```

## How the compression works

The app treats compression as a search. It tries settings from best to worst
quality, and for each setting it binary-searches for the highest quality that
still fits the target.

| File | Steps, best quality first |
|------|---------------------------|
| PDF  | Re-encode embedded photos/scans as JPEG (quality 95 → 60), then lower image resolution (DPI). Fonts are subset and streams compressed. Text and vector graphics are untouched. |
| JPEG | JPEG quality 95 → 60, then resolution. EXIF (orientation, camera data), color profile and DPI are kept. |
| PNG  | Lossless optimization first. Screenshots/graphics: slight downscale, then 256-color palette (transparency kept), then downscale. Photo-like PNGs: downscale, all colors kept. |
| TIFF | Lossless deflate first, then JPEG-compressed TIFF (quality 95 → 60), then resolution. Multi-page TIFFs supported. |

The file type is detected from the file contents, not the extension, and the
output keeps the input's format.

## Project files

| File | Purpose |
|------|---------|
| `gui.py` | Main window and the Compress tab (tkinter). Start here. |
| `compressor.py` | Compression logic, also usable as a command-line tool |
| `pdf_editor.py` | PDF Editor tab |
| `converter.py` | Convert to PDF tab |
| `requirements.txt` | Python dependencies |
| `Dockerfile` | Optional test environment for `compressor.py` |

## License

This project is licensed under the **GNU Affero General Public License v3.0**.
See [LICENSE](LICENSE).

You are free to use, copy, modify and share it, including commercially. If you
distribute a modified version (or offer it as a network service), you must also
share your source code under the same license.

The AGPL is required because the app is built on
[PyMuPDF](https://pymupdf.readthedocs.io/), which is AGPL-licensed.

### Third-party components

| Component | License |
|-----------|---------|
| [PyMuPDF](https://github.com/pymupdf/PyMuPDF) / MuPDF (Artifex) | AGPL-3.0 (commercial license also available from Artifex) |
| [Pillow](https://github.com/python-pillow/Pillow) | MIT-CMU |
| [pillow-heif](https://github.com/bigcat88/pillow_heif) | BSD-3-Clause; bundled libheif/libde265 are LGPL-3.0, x265 is GPL-2.0 |
| Python, tkinter / Tcl/Tk | PSF / Tcl license |
| [PyInstaller](https://pyinstaller.org/) (used to build the exe) | GPL-2.0 with bootloader exception |

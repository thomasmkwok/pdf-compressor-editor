"""Convert tab: turn images of many formats into PDF (one combined PDF or one PDF per image)."""

import io
import os
import queue
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageOps, ImageSequence

try:  # HEIC/HEIF support (iPhone photos) is optional
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass

APP = "PDF Compressor & Editor"
EXTS = ("*.jpg *.jpeg *.jpe *.jfif *.png *.tif *.tiff *.bmp *.dib *.gif *.webp *.heic *.heif "
        "*.avif *.jp2 *.j2k *.ico *.tga *.ppm *.pgm *.pbm *.pcx *.psd")
FILETYPES = [("Images", EXTS), ("All files", "*.*")]
PAGE_SIZES = {"Same as image": None, "A4": (595.28, 841.89), "Letter": (612, 792)}  # points
MARGINS = {"None": 0, "Small (10 mm)": 28.35, "Normal (20 mm)": 56.69}
DEFAULT_DPI = 96          # used when the image doesn't say
LOSSY = {"HEIF", "AVIF", "WEBP", "MPO", "JPEG2000"}  # re-encode these as JPEG, not PNG
EXIF_ROTATE = {3: 180, 6: 270, 8: 90}  # EXIF orientation -> counter-clockwise degrees


# ------------------------------------------------------------ Core logic ----

def _dpi(img):
    try:
        x, y = (float(v) for v in img.info.get("dpi", (0, 0)))
    except (TypeError, ValueError):
        return DEFAULT_DPI, DEFAULT_DPI
    if not (20 <= x <= 10000 and 20 <= y <= 10000):  # missing or bogus (e.g. JFIF 1x1)
        return DEFAULT_DPI, DEFAULT_DPI
    return x, y


def image_frames(path):
    """Yield (stream, rotate, width_px, height_px, dpi) for each page of an image file.

    JPEGs are embedded as-is (no quality loss), using the EXIF orientation as a page
    rotation where possible. Everything else becomes PNG (lossless) or, for lossy
    formats like HEIC/WEBP, a high-quality JPEG. Multi-page TIFFs give several pages.
    """
    with Image.open(path) as img:
        dpi = _dpi(img)
        orient = img.getexif().get(0x0112, 1)
        if img.format == "JPEG" and orient in (1, *EXIF_ROTATE) and \
                img.mode in ("L", "RGB", "CMYK"):
            with open(path, "rb") as f:
                data = f.read()
            w, h = img.size
            rot = EXIF_ROTATE.get(orient, 0)
            if rot % 180:
                w, h, dpi = h, w, dpi[::-1]
            yield data, rot, w, h, dpi
            return
        lossy = img.format in LOSSY
        frames = ImageSequence.Iterator(img) if img.format == "TIFF" else [img]
        for frame in frames:
            im = ImageOps.exif_transpose(frame.copy())
            has_alpha = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
            buf = io.BytesIO()
            if lossy:
                if has_alpha:  # flatten on white
                    bg = Image.new("RGB", im.size, "white")
                    bg.paste(im.convert("RGBA"), mask=im.convert("RGBA").getchannel("A"))
                    im = bg
                elif im.mode not in ("L", "RGB"):
                    im = im.convert("RGB")
                im.save(buf, "JPEG", quality=95, subsampling=0)
            else:
                if im.mode not in ("1", "L", "LA", "RGB", "RGBA"):
                    im = im.convert("RGBA" if has_alpha else "RGB")
                im.save(buf, "PNG")
            fdpi = _dpi(frame) if frame.info.get("dpi") else dpi
            yield buf.getvalue(), 0, im.width, im.height, fdpi


def add_image_pages(out, path, page_size=None, margin=0):
    """Append the pages of image `path` to the PyMuPDF document `out`. Returns page count."""
    import pymupdf

    n = 0
    for data, rot, w, h, (dx, dy) in image_frames(path):
        iw, ih = w * 72 / dx, h * 72 / dy  # natural size in points
        if page_size is None:
            pw, ph = iw + 2 * margin, ih + 2 * margin
        else:
            pw, ph = page_size
            if (iw > ih) != (pw > ph):  # match the page orientation to the image
                pw, ph = ph, pw
        page = out.new_page(width=pw, height=ph)
        aw, ah = pw - 2 * margin, ph - 2 * margin
        s = min(aw / iw, ah / ih)  # fit inside the margins, centered
        x, y = (pw - iw * s) / 2, (ph - ih * s) / 2
        page.insert_image(pymupdf.Rect(x, y, x + iw * s, y + ih * s), stream=data, rotate=rot)
        n += 1
    return n


def images_to_pdf(paths, dst, page_size=None, margin=0):
    """Write all images in `paths` (in order) into one new PDF. Returns the page count."""
    import pymupdf

    out = pymupdf.open()
    try:
        n = sum(add_image_pages(out, p, page_size, margin) for p in paths)
        out.save(dst, garbage=3, deflate=True)
        return n
    finally:
        out.close()


def fmt(b):
    return f"{b / 1048576:.2f} MB" if b >= 1048576 else f"{max(b / 1024, 1):.0f} KB"


# -------------------------------------------------------------------- UI ----

class ConvertTab(ttk.Frame):
    def __init__(self, master):
        super().__init__(master, padding=12)
        self.msgs = queue.Queue()
        self.paths = {}  # tree item id -> file path
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        bar = ttk.Frame(self)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        for text, cmd in [("Add images...", self.add_files), ("Move up", lambda: self.move(-1)),
                          ("Move down", lambda: self.move(1)), ("Remove", self.remove),
                          ("Clear all", self.clear)]:
            ttk.Button(bar, text=text, command=cmd).pack(side="left", padx=(0, 6))

        box = ttk.Frame(self)
        box.grid(row=1, column=0, sticky="nsew")
        self.tree = ttk.Treeview(box, columns=("pos", "name", "fmt", "px", "size"),
                                 show="headings", height=10, selectmode="extended")
        for col, text, width, anchor in [("pos", "#", 40, "center"), ("name", "File", 330, "w"),
                                         ("fmt", "Format", 80, "w"), ("px", "Pixels", 110, "w"),
                                         ("size", "Size", 80, "e")]:
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor=anchor, stretch=col == "name")
        sb = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.tree.bind("<Delete>", lambda e: self.remove())
        self.tree.bind("<Control-a>", lambda e: self.tree.selection_set(self.tree.get_children()))

        opts = ttk.LabelFrame(self, text="Options", padding=8)
        opts.grid(row=2, column=0, sticky="ew", pady=8)
        self.mode = tk.StringVar(value="combine")
        ttk.Radiobutton(opts, text="Combine all into one PDF", variable=self.mode,
                        value="combine").grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Radiobutton(opts, text="One PDF per image", variable=self.mode,
                        value="each").grid(row=0, column=2, columnspan=2, sticky="w", padx=(24, 0))
        ttk.Label(opts, text="Page size").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.page = tk.StringVar(value="Same as image")
        ttk.Combobox(opts, textvariable=self.page, values=list(PAGE_SIZES), width=15,
                     state="readonly").grid(row=1, column=1, sticky="w", padx=6, pady=(8, 0))
        ttk.Label(opts, text="Margin").grid(row=1, column=2, sticky="w", padx=(24, 0), pady=(8, 0))
        self.margin = tk.StringVar(value="None")
        ttk.Combobox(opts, textvariable=self.margin, values=list(MARGINS), width=15,
                     state="readonly").grid(row=1, column=3, sticky="w", padx=6, pady=(8, 0))

        self.btn = ttk.Button(self, text="Convert to PDF...", command=self.start)
        self.btn.grid(row=3, column=0, sticky="ew")
        self.bar = ttk.Progressbar(self, mode="determinate")
        self.bar.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        self.status = ttk.Label(self, text="Add images (JPEG, PNG, TIFF, BMP, GIF, WEBP, HEIC, "
                                           "AVIF, ...) to convert.")
        self.status.grid(row=5, column=0, sticky="w", pady=(8, 0))
        self.after(100, self.drain)

    # -- list
    def add_files(self):
        paths = filedialog.askopenfilenames(filetypes=FILETYPES)
        bad = []
        for p in paths:
            p = os.path.normpath(p)
            try:
                with Image.open(p) as im:
                    n = getattr(im, "n_frames", 1) if im.format == "TIFF" else 1
                    w, h = im.size
                    if im.getexif().get(0x0112, 1) in (5, 6, 7, 8):  # shown rotated 90°
                        w, h = h, w
                    info = (im.format + (f" ({n} p.)" if n > 1 else ""), f"{w} × {h}")
            except Exception:
                bad.append(os.path.basename(p))
                continue
            iid = self.tree.insert("", "end", values=("", os.path.basename(p), *info,
                                                      fmt(os.path.getsize(p))))
            self.paths[iid] = p
        self.renumber()
        if bad:
            messagebox.showerror(APP, "Not a supported image:\n" + "\n".join(bad))

    def move(self, step):
        sel = list(self.tree.selection())
        if not sel:
            return
        children = list(self.tree.get_children())
        for iid in sorted(sel, key=children.index, reverse=step > 0):
            idx = self.tree.index(iid) + step
            if not 0 <= idx < len(children):
                break  # block hit the top/bottom
            self.tree.move(iid, "", idx)
        self.renumber()

    def remove(self):
        for iid in self.tree.selection():
            self.tree.delete(iid)
            self.paths.pop(iid, None)
        self.renumber()

    def clear(self):
        self.tree.delete(*self.tree.get_children())
        self.paths.clear()
        self.renumber()

    def renumber(self):
        for i, iid in enumerate(self.tree.get_children(), 1):
            self.tree.set(iid, "pos", i)
        n = len(self.paths)
        self.status.configure(text=f"{n} image{'s' if n != 1 else ''}")

    # -- converting
    def start(self):
        paths = [self.paths[i] for i in self.tree.get_children()]
        if not paths:
            return messagebox.showerror(APP, "Please add images first.")
        first = paths[0]
        if self.mode.get() == "combine":
            name = os.path.splitext(os.path.basename(first))[0] + ".pdf" if len(paths) == 1 \
                else "images.pdf"
            dst = filedialog.asksaveasfilename(defaultextension=".pdf", initialfile=name,
                                               initialdir=os.path.dirname(first),
                                               filetypes=[("PDF files", "*.pdf")])
            if not dst:
                return
            jobs = [(paths, os.path.normpath(dst))]
        else:
            folder = filedialog.askdirectory(initialdir=os.path.dirname(first),
                                             title="Choose a folder for the PDFs")
            if not folder:
                return
            jobs, taken = [], set()
            for p in paths:  # never overwrite: name.pdf, name (2).pdf, ...
                dst = os.path.join(os.path.normpath(folder),
                                   os.path.splitext(os.path.basename(p))[0] + ".pdf")
                base, i = dst, 2
                while dst.lower() in taken or os.path.exists(dst):
                    dst = f"{os.path.splitext(base)[0]} ({i}).pdf"
                    i += 1
                taken.add(dst.lower())
                jobs.append(([p], dst))
        self.btn.configure(state="disabled")
        self.bar.configure(value=0, maximum=len(jobs))
        threading.Thread(target=self.work, args=(jobs, PAGE_SIZES[self.page.get()],
                                                 MARGINS[self.margin.get()]), daemon=True).start()

    def work(self, jobs, page_size, margin):
        done, errors = [], []
        for srcs, dst in jobs:
            self.msgs.put(("status", f"Converting {os.path.basename(srcs[0])}"
                                     + (f" + {len(srcs) - 1} more" if len(srcs) > 1 else "") + " ..."))
            try:
                n = images_to_pdf(srcs, dst, page_size, margin)
                done.append((dst, n))
            except Exception as e:
                errors.append(f"{os.path.basename(srcs[0])}: {e}")
            self.msgs.put(("step", None))
        self.msgs.put(("done", (done, errors)))

    def drain(self):
        while not self.msgs.empty():
            kind, data = self.msgs.get()
            if kind == "status":
                self.status.configure(text=data)
            elif kind == "step":
                self.bar.step(1)
            elif kind == "done":
                self.finish(*data)
        self.after(100, self.drain)

    def finish(self, done, errors):
        self.btn.configure(state="normal")
        self.bar.configure(value=0)
        if errors:
            messagebox.showerror(APP, "Some files could not be converted:\n\n" + "\n".join(errors))
        if not done:
            self.status.configure(text="Conversion failed.")
            return
        if len(done) == 1:
            dst, n = done[0]
            msg = f"Saved {n} page{'s' if n != 1 else ''} ({fmt(os.path.getsize(dst))}) to:\n{dst}"
        else:
            dst = done[0][0]
            msg = f"Saved {len(done)} PDFs to:\n{os.path.dirname(dst)}"
        self.status.configure(text=msg.replace("\n", " "))
        if messagebox.askyesno(APP, msg + "\n\nOpen the containing folder?"):
            subprocess.Popen(["explorer", "/select,", dst])

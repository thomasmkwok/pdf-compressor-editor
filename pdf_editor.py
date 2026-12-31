"""PDF editor tab: combine PDFs/images, rearrange, rotate and remove pages, save as PDF."""

import os
import subprocess
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from compressor import detect_type

APP = "PDF Compressor & Editor"
THUMB_H = 72      # thumbnail height in the page list
PREVIEW_H = 460   # preview height
FILETYPES = [("PDF / images", "*.pdf *.jpg *.jpeg *.jpe *.jfif *.png *.tif *.tiff"),
             ("PDF files", "*.pdf"), ("All files", "*.*")]


# ------------------------------------------------------------ Core logic ----

def open_as_pdf(path, password_prompt=None):
    """Open a PDF or image file as a PyMuPDF PDF document."""
    import pymupdf

    kind = detect_type(path)
    if kind is None:
        raise ValueError(f"{os.path.basename(path)}: unsupported file type.")
    if kind == "pdf":
        doc = pymupdf.open(path)
        if doc.needs_pass:
            while True:
                pw = password_prompt(os.path.basename(path)) if password_prompt else None
                if pw is None:
                    raise ValueError(f"{os.path.basename(path)}: password required.")
                if doc.authenticate(pw):
                    break
        return doc
    img = pymupdf.open(path)  # images (incl. multi-page TIFF) -> convert to PDF pages
    try:
        return pymupdf.open("pdf", img.convert_to_pdf())
    finally:
        img.close()


def build_pdf(pages, dst):
    """Write a new PDF from `pages`: a list of (source_doc, page_number, extra_rotation)."""
    import pymupdf

    out = pymupdf.open()
    try:
        for doc, pno, rot in pages:
            out.insert_pdf(doc, from_page=pno, to_page=pno)
            if rot:
                page = out[-1]
                page.set_rotation((page.rotation + rot) % 360)
        out.save(dst, garbage=3, deflate=True)
    finally:
        out.close()


def render(page, height, rot=0):
    """Render a page to a Tk PhotoImage of the given height."""
    import pymupdf

    rect = page.rect  # already accounts for the page's own rotation
    h = rect.width if rot % 180 else rect.height
    zoom = height / max(h, 1)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom).prerotate(rot), alpha=False)
    img = tk.PhotoImage(data=pix.tobytes("ppm"))
    w, h = img.width(), img.height()
    for box in ((0, 0, w, 1), (0, h - 1, w, h), (0, 0, 1, h), (w - 1, 0, w, h)):
        img.put("#9a9a9a", to=box)  # border so white pages stand out
    return img


# -------------------------------------------------------------------- UI ----

class EditorTab(ttk.Frame):
    def __init__(self, master):
        super().__init__(master, padding=12)
        self.docs = []     # open source documents (kept open until cleared)
        self.items = {}    # tree item id -> [doc, page_no, rotation, label]
        self.thumbs = {}   # tree item id -> PhotoImage (keep references)
        self.preview_img = None
        self.drag_item = None

        bar = ttk.Frame(self)
        bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        for text, cmd in [("Add files...", self.add_files), ("Move up", lambda: self.move(-1)),
                          ("Move down", lambda: self.move(1)), ("Rotate ⟲", lambda: self.rotate(-90)),
                          ("Rotate ⟳", lambda: self.rotate(90)), ("Remove", self.remove),
                          ("Clear all", self.clear)]:
            ttk.Button(bar, text=text, command=cmd).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="Save as PDF...", command=self.save).pack(side="right")

        style = ttk.Style(self)
        style.configure("Pages.Treeview", rowheight=THUMB_H + 8)
        left = ttk.Frame(self)
        left.grid(row=1, column=0, sticky="ns")
        self.tree = ttk.Treeview(left, style="Pages.Treeview", columns=("pos", "src"),
                                 show="tree headings", height=6, selectmode="extended")
        self.tree.heading("#0", text="Page")
        self.tree.heading("pos", text="#")
        self.tree.heading("src", text="Source")
        self.tree.column("#0", width=THUMB_H + 50, stretch=False)
        self.tree.column("pos", width=40, anchor="center", stretch=False)
        self.tree.column("src", width=240)
        sb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="y")
        sb.pack(side="left", fill="y")

        self.preview = ttk.Label(self, text="Add PDF or image files to start.\n\n"
                                            "Drag pages to reorder.\nCtrl/Shift-click to select several.",
                                 anchor="center", justify="center", width=50)
        self.preview.grid(row=1, column=1, sticky="nsew", padx=(12, 0))
        self.status = ttk.Label(self, text="0 pages")
        self.status.grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 0))

        self.tree.bind("<<TreeviewSelect>>", lambda e: self.show_preview())
        self.tree.bind("<ButtonPress-1>", self.drag_start, add="+")
        self.tree.bind("<B1-Motion>", self.drag_motion, add="+")
        self.tree.bind("<Delete>", lambda e: self.remove())
        self.tree.bind("<Control-a>", lambda e: self.tree.selection_set(self.tree.get_children()))

    # -- adding / removing
    def add_files(self):
        paths = filedialog.askopenfilenames(filetypes=FILETYPES)
        if not paths:
            return
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            for p in paths:
                try:
                    doc = open_as_pdf(p, self.ask_password)
                except Exception as e:
                    messagebox.showerror(APP, str(e))
                    continue
                self.docs.append(doc)
                name = os.path.basename(p)
                for pno in range(doc.page_count):
                    label = f"{name}  (p. {pno + 1}/{doc.page_count})"
                    iid = self.tree.insert("", "end", values=("", label))
                    self.items[iid] = [doc, pno, 0, label]
                    self.refresh_thumb(iid)
                    if pno % 10 == 0:
                        self.update_idletasks()
        finally:
            self.config(cursor="")
        self.renumber()

    def ask_password(self, name):
        return simpledialog.askstring(APP, f"{name} is password-protected.\nPassword:",
                                      show="*", parent=self)

    def remove(self):
        for iid in self.tree.selection():
            self.tree.delete(iid)
            self.items.pop(iid, None)
            self.thumbs.pop(iid, None)
        self.renumber()
        self.show_preview()

    def clear(self):
        if self.items and not messagebox.askyesno(APP, "Remove all pages?"):
            return
        self.tree.delete(*self.tree.get_children())
        self.items.clear()
        self.thumbs.clear()
        for d in self.docs:
            d.close()
        self.docs.clear()
        self.renumber()
        self.show_preview()

    # -- reordering / rotating
    def move(self, step):
        sel = list(self.tree.selection())
        if not sel:
            return
        children = list(self.tree.get_children())
        order = sorted(sel, key=children.index, reverse=step > 0)
        for iid in order:
            idx = self.tree.index(iid) + step
            if 0 <= idx < len(children):
                self.tree.move(iid, "", idx)
            else:
                break  # block hit the top/bottom
        self.tree.see(order[-1])
        self.renumber()

    def drag_start(self, event):
        self.drag_item = self.tree.identify_row(event.y)

    def drag_motion(self, event):
        target = self.tree.identify_row(event.y)
        if self.drag_item and target and target != self.drag_item:
            self.tree.move(self.drag_item, "", self.tree.index(target))
            self.renumber()

    def rotate(self, deg):
        for iid in self.tree.selection():
            self.items[iid][2] = (self.items[iid][2] + deg) % 360
            self.refresh_thumb(iid)
        self.show_preview()

    # -- display
    def refresh_thumb(self, iid):
        doc, pno, rot, _ = self.items[iid]
        self.thumbs[iid] = render(doc[pno], THUMB_H, rot)
        self.tree.item(iid, image=self.thumbs[iid])

    def renumber(self):
        for i, iid in enumerate(self.tree.get_children(), 1):
            self.tree.set(iid, "pos", i)
        n = len(self.items)
        self.status.configure(text=f"{n} page{'s' if n != 1 else ''}")

    def show_preview(self):
        sel = self.tree.selection()
        if not sel or sel[0] not in self.items:
            self.preview_img = None
            self.preview.configure(image="", text="Select a page to preview." if self.items else
                                   "Add PDF or image files to start.")
            return
        doc, pno, rot, _ = self.items[sel[0]]
        self.preview_img = render(doc[pno], PREVIEW_H, rot)
        self.preview.configure(image=self.preview_img, text="")

    # -- saving
    def save(self):
        order = self.tree.get_children()
        if not order:
            return messagebox.showerror(APP, "There are no pages to save.")
        dst = filedialog.asksaveasfilename(defaultextension=".pdf", initialfile="combined.pdf",
                                           filetypes=[("PDF files", "*.pdf")])
        if not dst:
            return
        dst = os.path.normpath(dst)
        if any(d.name and os.path.abspath(d.name) == os.path.abspath(dst) for d in self.docs):
            return messagebox.showerror(APP, "Can't overwrite a file that is open in the editor.\n"
                                             "Please choose a different name.")
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            build_pdf([tuple(self.items[i][:3]) for i in order], dst)
        except Exception as e:
            return messagebox.showerror(APP, f"Save failed:\n{e}")
        finally:
            self.config(cursor="")
        if messagebox.askyesno(APP, f"Saved {len(order)} pages to:\n{dst}\n\nOpen the containing folder?"):
            subprocess.Popen(["explorer", "/select,", dst])

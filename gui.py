"""Desktop GUI: compress PDF / JPEG / PNG / TIFF files to a target size, edit PDFs, convert images to PDF."""

import os
import queue
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from compressor import TYPE_NAMES, compress_to_size, detect_type
from converter import ConvertTab
from pdf_editor import EditorTab

APP = "PDF Compressor & Editor"
UNITS = {"MB": 1024 * 1024, "KB": 1024}
FILETYPES = [("PDF / JPEG / PNG / TIFF", "*.pdf *.jpg *.jpeg *.jpe *.jfif *.png *.tif *.tiff"),
             ("All files", "*.*")]
DEFAULT_EXT = {"pdf": ".pdf", "jpeg": ".jpg", "png": ".png", "tiff": ".tif"}


def fmt(b):
    return f"{b / 1048576:.2f} MB" if b >= 1048576 else f"{b / 1024:.0f} KB"


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP)
        self.resizable(False, False)
        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=6, pady=6)
        nb.add(CompressTab(nb), text="  Compress  ")
        nb.add(EditorTab(nb), text="  PDF Editor  ")
        nb.add(ConvertTab(nb), text="  Convert to PDF  ")


class CompressTab(ttk.Frame):
    def __init__(self, master):
        super().__init__(master)
        self.msgs = queue.Queue()
        self.kind = None

        pad = {"padx": 12, "pady": 6}
        frm = ttk.Frame(self, padding=12)
        frm.pack(fill="both", expand=True)
        frm.columnconfigure(1, weight=1)
        frm.rowconfigure(6, weight=1)

        ttk.Label(frm, text="Input file").grid(row=0, column=0, sticky="w", **pad)
        self.src = tk.StringVar()
        ttk.Entry(frm, textvariable=self.src, width=55, state="readonly").grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(frm, text="Browse...", command=self.pick_src).grid(row=0, column=2, **pad)

        ttk.Label(frm, text="Detected type").grid(row=1, column=0, sticky="w", **pad)
        self.type_lbl = ttk.Label(frm, text="-")
        self.type_lbl.grid(row=1, column=1, sticky="w", **pad)

        ttk.Label(frm, text="Save as").grid(row=2, column=0, sticky="w", **pad)
        self.dst = tk.StringVar()
        ttk.Entry(frm, textvariable=self.dst, width=55).grid(row=2, column=1, sticky="ew", **pad)
        ttk.Button(frm, text="Browse...", command=self.pick_dst).grid(row=2, column=2, **pad)

        ttk.Label(frm, text="Target size").grid(row=3, column=0, sticky="w", **pad)
        row = ttk.Frame(frm)
        row.grid(row=3, column=1, sticky="w", **pad)
        self.size = tk.StringVar(value="2")
        ttk.Entry(row, textvariable=self.size, width=10).pack(side="left")
        self.unit = tk.StringVar(value="MB")
        ttk.Combobox(row, textvariable=self.unit, values=list(UNITS), width=5,
                     state="readonly").pack(side="left", padx=6)
        self.gray = tk.BooleanVar()
        ttk.Checkbutton(row, text="Convert to grayscale", variable=self.gray).pack(side="left", padx=12)

        self.btn = ttk.Button(frm, text="Compress", command=self.start)
        self.btn.grid(row=4, column=0, columnspan=3, sticky="ew", **pad)
        self.bar = ttk.Progressbar(frm, mode="determinate")
        self.bar.grid(row=5, column=0, columnspan=3, sticky="ew", **pad)

        self.log = tk.Text(frm, height=12, width=80, state="disabled", font=("Consolas", 9))
        self.log.grid(row=6, column=0, columnspan=3, sticky="nsew", **pad)

        self.after(100, self.drain)

    def pick_src(self):
        p = filedialog.askopenfilename(filetypes=FILETYPES)
        if not p:
            return
        p = os.path.normpath(p)
        kind = detect_type(p)
        if kind is None:
            self.type_lbl.configure(text="Unsupported")
            return messagebox.showerror(APP, "Unsupported file type.\nSupported: PDF, JPEG, PNG, TIFF.")
        self.kind = kind
        self.src.set(p)
        self.type_lbl.configure(text=TYPE_NAMES[kind])
        base, ext = os.path.splitext(p)
        # keep the original extension unless it doesn't match the real type
        if DEFAULT_EXT[kind] != ext.lower() and not (
                kind == "jpeg" and ext.lower() in (".jpeg", ".jpe", ".jfif")) and not (
                kind == "tiff" and ext.lower() == ".tiff"):
            ext = DEFAULT_EXT[kind]
        self.dst.set(base + "_compressed" + ext)
        self.write(f"Selected: {os.path.basename(p)} ({fmt(os.path.getsize(p))}) - {TYPE_NAMES[kind]}")

    def pick_dst(self):
        ext = os.path.splitext(self.dst.get())[1] or ".pdf"
        p = filedialog.asksaveasfilename(defaultextension=ext,
                                         filetypes=[(f"{ext} file", "*" + ext)],
                                         initialfile=os.path.basename(self.dst.get()))
        if p:
            self.dst.set(os.path.normpath(p))

    def write(self, line):
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def drain(self):
        while not self.msgs.empty():
            kind, data = self.msgs.get()
            if kind == "log":
                self.write(data)
            elif kind == "done":
                self.finish(data)
        self.after(100, self.drain)

    def start(self):
        src, dst = self.src.get().strip(), self.dst.get().strip()
        if not os.path.isfile(src):
            return messagebox.showerror(APP, "Please choose an input file.")
        if not dst:
            return messagebox.showerror(APP, "Please choose where to save.")
        if os.path.abspath(src) == os.path.abspath(dst):
            return messagebox.showerror(APP, "Output must differ from the input file.")
        try:
            target = int(float(self.size.get()) * UNITS[self.unit.get()])
            assert target > 0
        except (ValueError, AssertionError):
            return messagebox.showerror(APP, "Invalid target size.")

        self.btn.configure(state="disabled")
        self.bar.configure(mode="indeterminate")
        self.bar.start(12)
        self.write(f"Target {fmt(target)}: aiming for {fmt(0.925 * target)} - {fmt(0.975 * target)} ...")
        threading.Thread(target=self.work, args=(src, dst, target, self.gray.get()),
                         daemon=True).start()

    def work(self, src, dst, target, gray):
        try:
            os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
            result = compress_to_size(src, dst, target, gray,
                                      progress=lambda m: self.msgs.put(("log", m)))
            self.msgs.put(("done", (dst, target, result)))
        except Exception as e:
            self.msgs.put(("done", e))

    def finish(self, data):
        self.bar.stop()
        self.bar.configure(mode="determinate", value=0)
        self.btn.configure(state="normal")
        if isinstance(data, Exception):
            self.write(f"ERROR: {data}")
            return messagebox.showerror(APP, str(data))
        dst, target, r = data
        pct = (1 - r["final"] / r["original"]) * 100
        summary = (f"{fmt(r['original'])} -> {fmt(r['final'])} ({pct:.1f}% smaller)\n"
                   f"Settings: {r['setting']}\nSaved to: {dst}")
        if r["fits"] and r["final"] < 0.75 * target and not r["setting"].startswith("unchanged"):
            summary += ("\n\nNote: the file is smaller than the target because this is "
                        "already the best-quality setting.")
        self.write(("Done! " if r["fits"] else "Target not reachable; smallest result saved. ") + summary)
        title = "Done" if r["fits"] else "Target size not reached"
        if messagebox.askyesno(title, summary + "\n\nOpen the containing folder?"):
            subprocess.Popen(["explorer", "/select,", dst])


if __name__ == "__main__":
    App().mainloop()

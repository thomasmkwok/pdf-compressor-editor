"""Compress a PDF, JPEG, PNG or TIFF to a target file size.

The file type is auto-detected from the file contents (magic bytes), not the
extension, and the output keeps the same format as the input.

Strategy: a list of stages in order of preference (best quality first). Each
stage has one integer knob (JPEG quality, DPI, or scale) where a larger value
means better quality and a bigger file. Each stage is binary-searched for the
largest value that fits, so the result lands just under the target (within
CLOSE_ENOUGH) instead of jumping between coarse presets. A SAFETY margin keeps
the result a little below the requested size (4 MB target -> 3.7-3.9 MB).
  - PDF:  every embedded image is re-encoded as JPEG with Pillow.
          1) quality 95 -> 60 at full resolution, 2) downsample to a DPI cap.
  - JPEG: 1) quality 95 -> 60, 2) downscale (quality 70).
  - TIFF: 0) lossless deflate, 1) JPEG-in-TIFF quality 95 -> 60, 2) downscale.
  - PNG:  0) lossless optimization, then for graphics/screenshots:
          1) mild downscale (>= 75%, all colors), 2) 256-color palette
          (transparency kept), 3) downscale (256 colors);
          for photo-like PNGs (> 65536 colors): 1) downscale, all colors.
"""

import io
import math
import os
import shutil
import tempfile

TYPE_NAMES = {"pdf": "PDF", "jpeg": "JPEG image", "png": "PNG image", "tiff": "TIFF image"}
SAFETY = 0.975           # results stay <= 97.5% of the requested target (4 MB -> <= 3.9 MB)
CLOSE_ENOUGH = 0.95      # stop searching once the result is >= 95% of that limit
Q_MIN, Q_MAX = 60, 95    # JPEG quality range searched at full resolution
Q_DOWNSCALE = 70         # JPEG quality used while downscaling
CACHE_PIXELS = 150e6     # cache decoded PDF images if their total is below this


def detect_type(path):
    """Return 'pdf', 'jpeg', 'png', 'tiff', or None based on the file's magic bytes."""
    with open(path, "rb") as f:
        head = f.read(1024)
    if b"%PDF-" in head:  # PDF header may be preceded by junk bytes
        return "pdf"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):  # incl. BigTIFF
        return "tiff"
    return None


# ------------------------------------------------------------- Search ----

def maximize(lo, hi, size_of, target):
    """Largest integer x in [lo, hi] with size_of(x) <= target (size grows with x).

    Returns None if even `lo` is too big. Stops early once a fitting result is
    within CLOSE_ENOUGH of the target.
    """
    if size_of(hi) <= target:
        return hi
    if size_of(lo) > target:
        return None
    while hi - lo > 1:
        mid = (lo + hi) // 2
        s = size_of(mid)
        if s <= target:
            lo = mid
            if s >= CLOSE_ENOUGH * target:
                break
        else:
            hi = mid
    return lo


def staged_search(stages, target, report):
    """Run `stages` in order; return (payload, size, description, fits).

    Each stage is (lo, hi, encode, label): `encode(x)` returns (payload, size)
    and `label(x)` describes setting x. A stage with lo == hi is a single try.
    If nothing fits, the smallest result tried is returned with fits=False.
    """
    tried = []
    for lo, hi, encode, label in stages:
        cache = {}

        def size_of(x, encode=encode, label=label, cache=cache):
            if x not in cache:
                report(f"Trying {label(x)} ...")
                payload, size = encode(x)
                report(f"  -> {size / 1024:.0f} KB")
                cache[x] = (payload, size)
                tried.append((size, payload, label(x)))
            return cache[x][1]

        x = maximize(lo, hi, size_of, target)
        if x is not None:
            return cache[x][0], cache[x][1], label(x), True
    size, payload, desc = min(tried, key=lambda t: t[0])
    return payload, size, desc, False


def resized(img, scale):
    from PIL import Image

    if scale >= 1.0:
        return img
    return img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))),
                      Image.LANCZOS)


# ---------------------------------------------------------------- PDF ----

def collect_pdf_images(doc):
    """Find re-encodable images: list of dicts with xref, size, effective DPI."""
    # effective DPI = image pixels / displayed size (max over all placements)
    dpis = {}
    for page in doc:
        for info in page.get_image_info(xrefs=True):
            xref = info.get("xref", 0)
            x0, y0, x1, y1 = info["bbox"]
            area_in2 = abs((x1 - x0) * (y1 - y0)) / 5184  # 72 pt per inch
            if xref > 0 and area_in2 > 0.0001:
                dpi = math.sqrt(info["width"] * info["height"] / area_in2)
                dpis[xref] = max(dpis.get(xref, 0), dpi)

    images, seen = [], set()
    for page in doc:
        for xref, smask, w, h, bpc, *_rest in page.get_images(full=True):
            filt = _rest[3] if len(_rest) > 3 else ""
            if xref in seen:
                continue
            seen.add(xref)
            if (smask or bpc == 1 or w * h < 64 * 64
                    or filt in ("JBIG2Decode", "CCITTFaxDecode")
                    or doc.xref_get_key(xref, "ImageMask")[1] == "true"
                    or doc.xref_get_key(xref, "Mask")[0] != "null"):
                continue  # masks / transparency / bitonal: leave untouched
            images.append({"xref": xref, "w": w, "h": h, "dpi": dpis.get(xref, 300.0),
                           "raw_len": len(doc.xref_stream_raw(xref))})
    return images


def decode_pdf_image(doc, xref):
    """Decode a PDF image to a Pillow image (RGB or L)."""
    import pymupdf
    from PIL import Image

    pix = pymupdf.Pixmap(doc, xref)
    if pix.alpha:
        pix = pymupdf.Pixmap(pix, 0)
    if pix.colorspace is None or pix.colorspace.n not in (1, 3):
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    return Image.frombytes("L" if pix.n == 1 else "RGB", (pix.width, pix.height), pix.samples)


def pdf_attempt(src, dst, images, load, quality, dpi_cap, grayscale):
    """Write `src` to `dst` with images re-encoded at JPEG `quality`, capped at `dpi_cap`."""
    import pymupdf

    doc = pymupdf.open(src)
    try:
        for im in images:
            scale = min(1.0, dpi_cap / im["dpi"]) if dpi_cap else 1.0
            img = resized(load(im["xref"]), scale)
            if grayscale and img.mode != "L":
                img = img.convert("L")
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=quality, optimize=True)
            data = buf.getvalue()
            if scale >= 1.0 and not grayscale and len(data) >= im["raw_len"]:
                continue  # re-encoding would not help this image: keep the original
            xref = im["xref"]
            doc.update_stream(xref, data, compress=False)
            for key, val in (("Filter", "/DCTDecode"), ("DecodeParms", "null"),
                             ("Decode", "null"), ("Width", str(img.width)),
                             ("Height", str(img.height)), ("BitsPerComponent", "8"),
                             ("ColorSpace", "/DeviceGray" if img.mode == "L" else "/DeviceRGB")):
                doc.xref_set_key(xref, key, val)
        try:
            doc.subset_fonts()
        except Exception:  # subsetting is optional
            pass
        doc.save(dst, garbage=4, deflate=True, deflate_images=True,
                 deflate_fonts=True, use_objstms=1)
    finally:
        doc.close()
    return os.path.getsize(dst)


def compress_pdf(src, target_bytes, grayscale, report, workdir):
    """Returns (path, size, setting, fits)."""
    import pymupdf

    doc = pymupdf.open(src)
    try:
        images = collect_pdf_images(doc)
        total_px = sum(im["w"] * im["h"] for im in images)
        report(f"PDF: {doc.page_count} pages, {len(images)} compressible images")
        cache = {} if total_px <= CACHE_PIXELS else None

        def load(xref):
            if cache is None:
                return decode_pdf_image(doc, xref)
            if xref not in cache:
                cache[xref] = decode_pdf_image(doc, xref)
            return cache[xref]

        counter = iter(range(10**6))

        def attempt(quality, dpi_cap):
            out = os.path.join(workdir, f"try_{next(counter)}.pdf")
            return out, pdf_attempt(src, out, images, load, quality, dpi_cap, grayscale)

        gray = ", grayscale" if grayscale else ""
        if not images:
            stages = [(0, 0, lambda _: attempt(Q_MAX, None),
                       lambda _: "structure/font optimization (no compressible images)")]
        else:
            max_dpi = max(16, int(max(im["dpi"] for im in images)))
            stages = [
                (Q_MIN, Q_MAX, lambda q: attempt(q, None),
                 lambda q: f"full resolution, JPEG quality {q}{gray}"),
                (10, max_dpi - 1, lambda d: attempt(Q_DOWNSCALE, d),
                 lambda d: f"images <= {d} DPI, JPEG quality {Q_DOWNSCALE}{gray}"),
            ]
        return staged_search(stages, target_bytes, report)
    finally:
        doc.close()


# ------------------------------------------------------- JPEG / TIFF ----

def load_frames(src, grayscale):
    """Load all frames as RGB/L/CMYK images suitable for JPEG encoding."""
    from PIL import Image, ImageSequence

    im = Image.open(src)
    info = dict(im.info)
    frames = []
    for frame in ImageSequence.Iterator(im):
        f = frame.copy()
        if f.mode in ("RGBA", "LA", "PA") or (f.mode == "P" and "transparency" in f.info):
            f = f.convert("RGBA")
            bg = Image.new("RGB", f.size, "white")
            bg.paste(f, mask=f.getchannel("A"))
            f = bg
        elif f.mode not in ("RGB", "L", "CMYK"):
            # e.g. 16-bit, 1-bit, palette, YCbCr: normalize for JPEG encoding
            if f.mode.startswith("I;16") or f.mode == "I":
                f = f.convert("I").point(lambda v: v * (1 / 256)).convert("L")  # 16 -> 8 bit
            else:
                f = f.convert("RGB")
        if grayscale and f.mode != "L":
            f = f.convert("L")
        frames.append(f)
    return frames, info


def save_kwargs(info, scale):
    kw = {}
    if info.get("icc_profile"):
        kw["icc_profile"] = info["icc_profile"]
    if info.get("dpi"):
        # keep the same physical print size after downscaling
        kw["dpi"] = tuple(max(1, round(float(d) * scale)) for d in info["dpi"])
    return kw


def encode_image(frames, info, kind, scale, quality, lossless=False):
    frames = [resized(f, scale) for f in frames]
    kw = save_kwargs(info, scale)
    buf = io.BytesIO()
    if kind == "jpeg":
        if info.get("exif"):
            kw["exif"] = info["exif"]  # keeps orientation, camera data
        # fixed 4:2:0 subsampling: switching it by quality makes sizes jump
        frames[0].save(buf, "JPEG", quality=quality, optimize=True,
                       progressive=True, subsampling=2, **kw)
    else:  # tiff
        if lossless:
            comp = {"compression": "tiff_adobe_deflate"}
        else:
            comp = {"compression": "jpeg", "quality": quality}
            # YCbCr enables chroma subsampling: ~2x smaller than RGB JPEG-in-TIFF
            frames = [f.convert("YCbCr") if f.mode == "RGB" else f for f in frames]
        frames[0].save(buf, "TIFF", save_all=len(frames) > 1,
                       append_images=frames[1:], **comp, **kw)
    return buf.getvalue()


def px(w, h, scale):
    return f"{max(1, round(w * scale))} x {max(1, round(h * scale))} px"


def compress_image(src, kind, target_bytes, grayscale, report):
    """JPEG / TIFF. Returns (bytes, setting, fits)."""
    frames, info = load_frames(src, grayscale)
    w, h = frames[0].size
    pages = f", {len(frames)} pages" if len(frames) > 1 else ""
    report(f"Image: {w} x {h} px, mode {frames[0].mode}{pages}")

    def enc(scale, q, lossless=False):
        data = encode_image(frames, info, kind, scale, q, lossless)
        return data, len(data)

    tiff = " (JPEG-compressed TIFF)" if kind == "tiff" else ""
    stages = []
    if kind == "tiff":
        stages.append((0, 0, lambda _: enc(1.0, 0, True), lambda _: "lossless (deflate)"))
    stages += [
        (Q_MIN, Q_MAX, lambda q: enc(1.0, q), lambda q: f"{w} x {h} px, JPEG quality {q}{tiff}"),
        (10, 999, lambda s: enc(s / 1000, Q_DOWNSCALE),
         lambda s: f"{px(w, h, s / 1000)}, JPEG quality {Q_DOWNSCALE}{tiff}"),
    ]
    data, _, setting, fits = staged_search(stages, target_bytes, report)
    return data, setting, fits


# ---------------------------------------------------------------- PNG ----

def load_png(src, grayscale):
    """Load a PNG as RGB/RGBA/L/LA, keeping transparency."""
    from PIL import Image

    im = Image.open(src)
    info = dict(im.info)
    im.load()
    if im.mode == "P":
        im = im.convert("RGBA" if "transparency" in im.info else "RGB")
    elif im.mode in ("I;16", "I;16B", "I"):
        im = im.convert("I").point(lambda v: v * (1 / 256)).convert("L")  # 16 -> 8 bit
    elif im.mode == "1":
        im = im.convert("L")
    elif im.mode not in ("RGB", "RGBA", "L", "LA"):
        im = im.convert("RGBA")
    if grayscale and im.mode in ("RGB", "RGBA"):
        im = im.convert("LA" if im.mode == "RGBA" else "L")
    return im, info


def encode_png(im, info, scale, colors=None):
    """PNG bytes; `colors` = palette size for lossy quantization (None = lossless)."""
    from PIL import Image

    im = resized(im, scale)
    kw = save_kwargs(info, scale)
    if colors:
        alpha = im.mode in ("RGBA", "LA")
        im = im.convert("RGBA" if alpha else "RGB").quantize(
            colors=colors,
            method=Image.Quantize.FASTOCTREE if alpha else Image.Quantize.MEDIANCUT)
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True, **kw)
    return buf.getvalue()


def compress_png(src, target_bytes, grayscale, report):
    """Returns (bytes, setting, fits)."""
    im, info = load_png(src, grayscale)
    w, h = im.size
    report(f"Image: {w} x {h} px, mode {im.mode}")

    def enc(scale, colors=None):
        data = encode_png(im, info, scale, colors)
        return data, len(data)

    lossless = (0, 0, lambda _: enc(1.0), lambda _: "lossless optimization")
    if im.getcolors(maxcolors=1 << 16) is None:
        # photo-like (many colors): a 256-color palette looks bad and jumps far
        # below the target, so downscale with all colors kept instead
        report("Photo-like PNG: downscaling with all colors kept")
        stages = [lossless,
                  (10, 999, lambda s: enc(s / 1000), lambda s: f"{px(w, h, s / 1000)}, all colors")]
    else:
        # graphics / screenshots: a 256-color palette is nearly invisible
        stages = [
            lossless,
            # mild downscale with all colors kept (fills the gap to the 256-color step)
            (750, 999, lambda s: enc(s / 1000), lambda s: f"{px(w, h, s / 1000)}, all colors"),
            (0, 0, lambda _: enc(1.0, 256), lambda _: f"{w} x {h} px, 256 colors"),
            (10, 999, lambda s: enc(s / 1000, 256), lambda s: f"{px(w, h, s / 1000)}, 256 colors"),
        ]
    data, _, setting, fits = staged_search(stages, target_bytes, report)
    return data, setting, fits


# --------------------------------------------------------------- Main ----

def compress_to_size(src, dst, target_bytes, grayscale=False, progress=None):
    """Compress `src` into `dst` aiming for size <= SAFETY * target_bytes.

    The result normally lands at ~93-97.5% of the target (e.g. 3.7-3.9 MB for
    4 MB). Returns a dict with the result details. `progress(msg)` is called
    with status updates if provided.
    """
    def report(msg):
        if progress:
            progress(msg)

    kind = detect_type(src)
    if kind is None:
        raise ValueError("Unsupported file type. Supported: PDF, JPEG, PNG, TIFF.")
    report(f"Detected file type: {TYPE_NAMES[kind]}")

    target_bytes = int(target_bytes * SAFETY)  # safety margin below the requested size
    original = os.path.getsize(src)
    if original <= target_bytes and not grayscale:
        shutil.copyfile(src, dst)
        return {"type": kind, "original": original, "final": original, "fits": True,
                "setting": "unchanged (already under target)"}

    workdir = tempfile.mkdtemp(prefix="fc_")
    try:
        if kind == "pdf":
            path, size, setting, fits = compress_pdf(src, target_bytes, grayscale, report, workdir)
        else:
            if kind == "png":
                data, setting, fits = compress_png(src, target_bytes, grayscale, report)
            else:
                data, setting, fits = compress_image(src, kind, target_bytes, grayscale, report)
            path, size = os.path.join(workdir, "out"), len(data)
            with open(path, "wb") as f:
                f.write(data)

        # Never return something larger than the original.
        if size >= original and not grayscale:
            shutil.copyfile(src, dst)
            size = original
            setting = "unchanged (compression did not reduce size)"
        else:
            shutil.copyfile(path, dst)
            if grayscale and "grayscale" not in setting:
                setting += ", grayscale"
        return {"type": kind, "original": original, "final": size, "fits": fits,
                "setting": setting}
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    # CLI: compressor.py SRC DST TARGET_BYTES [--gray]
    # Prints progress lines, then a final "RESULT {json}" line.
    import json
    import sys

    src, dst, target = sys.argv[1], sys.argv[2], int(sys.argv[3])
    gray = "--gray" in sys.argv[4:]
    res = compress_to_size(src, dst, target, gray, progress=lambda m: print(m, flush=True))
    print("RESULT " + json.dumps(res), flush=True)

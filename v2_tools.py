import shutil
import tempfile
from pathlib import Path

import fitz  # PyMuPDF
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import FileResponse

router = APIRouter()


def _make_workdir(bg: BackgroundTasks) -> Path:
    tmpdir = Path(tempfile.mkdtemp(prefix="pdfstudio_v2_"))
    bg.add_task(shutil.rmtree, tmpdir, True)
    return tmpdir


def _get_uploads(form):
    return [
        v for _, v in form.multi_items()
        if hasattr(v, "read") and getattr(v, "filename", None)
    ]


@router.post("/api/id-card-a4")
async def id_card_a4(request: Request, bg: BackgroundTasks):
    form = await request.form()
    uploads = _get_uploads(form)
    if not uploads:
        raise HTTPException(400, "Kam se kam 1 ID card photo ya PDF upload karein.")

    layout = str(form.get("layout", "vertical"))
    card_size = str(form.get("card_size", "standard"))
    border = str(form.get("border", "dashed"))

    images = []
    for up in uploads[:4]:
        raw = await up.read()
        if not raw:
            continue
        name = (up.filename or "").lower()
        if name.endswith(".pdf"):
            src = fitz.open(stream=raw, filetype="pdf")
            for pno in range(min(2, len(src))):
                pix = src[pno].get_pixmap(dpi=200, alpha=False)
                images.append(pix.tobytes("png"))
            src.close()
        else:
            images.append(raw)

    if not images:
        raise HTTPException(400, "Valid image ya PDF nahi mili.")

    mm = 2.83465
    card_w, card_h = (105 * mm, 66 * mm) if card_size == "large" else (85.6 * mm, 54 * mm)
    a4_w, a4_h = fitz.paper_size("a4")
    gap = 24.0

    if layout in ("side-by-side", "4-copies"):
        max_w = (a4_w - 3 * gap) / 2
        if card_w > max_w:
            scale = max_w / card_w
            card_w *= scale
            card_h *= scale

    out_doc = fitz.open()
    page = out_doc.new_page(width=a4_w, height=a4_h)
    slots = []

    if layout == "side-by-side":
        total_w = card_w * min(2, len(images)) + gap * (min(2, len(images)) - 1)
        start_x = (a4_w - total_w) / 2
        y = 70.0
        for idx, img in enumerate(images[:2]):
            x = start_x + idx * (card_w + gap)
            slots.append((fitz.Rect(x, y, x + card_w, y + card_h), img))
    elif layout == "4-copies":
        grid_imgs = (images * 4)[:4]
        start_x = (a4_w - (2 * card_w + gap)) / 2
        start_y = 70.0
        for idx, img in enumerate(grid_imgs):
            row, col = divmod(idx, 2)
            x = start_x + col * (card_w + gap)
            y = start_y + row * (card_h + gap)
            slots.append((fitz.Rect(x, y, x + card_w, y + card_h), img))
    else:
        x = (a4_w - card_w) / 2
        start_y = 70.0
        for idx, img in enumerate(images[:4]):
            y = start_y + idx * (card_h + gap)
            if y + card_h > a4_h - 30:
                break
            slots.append((fitz.Rect(x, y, x + card_w, y + card_h), img))

    try:
        for rect, img in slots:
            page.insert_image(rect, stream=img, keep_proportion=True)
            if border == "dashed":
                page.draw_rect(rect, color=(0.55, 0.55, 0.55), width=0.6, dashes="[3 3]")
    except Exception as e:
        out_doc.close()
        raise HTTPException(400, f"Image process nahi ho saki: {e}")

    workdir = _make_workdir(bg)
    out_path = workdir / "id-card-a4.pdf"
    out_doc.save(out_path, garbage=4, deflate=True)
    out_doc.close()
    return FileResponse(out_path, media_type="application/pdf", filename="id-card-a4.pdf")


@router.post("/api/page-numbers")
async def page_numbers(request: Request, bg: BackgroundTasks):
    form = await request.form()
    uploads = _get_uploads(form)
    if not uploads:
        raise HTTPException(400, "Koi PDF file upload karein.")

    raw = await uploads[0].read()
    position = str(form.get("position", "bottom-center"))
    fmt = str(form.get("format_style", "page_of"))
    header_text = str(form.get("header_text", "")).strip()
    skip_first = str(form.get("skip_first", "no")) == "yes"
    try:
        start_num = max(1, int(str(form.get("start_num", "1")).strip() or "1"))
    except ValueError:
        start_num = 1

    try:
        doc = fitz.open(stream=raw, filetype="pdf")
    except Exception:
        raise HTTPException(400, "Valid PDF file upload karein.")

    numbered_count = max(1, len(doc) - (1 if skip_first else 0))
    end_num = start_num + numbered_count - 1
    margin = 28.0

    for i, page in enumerate(doc):
        w, h = page.rect.width, page.rect.height
        is_top = position.startswith("top")

        if header_text and not (skip_first and i == 0):
            h_box = fitz.Rect(margin, h - 26, w - margin, h - 8) if is_top else fitz.Rect(margin, 10, w - margin, 28)
            page.insert_textbox(h_box, header_text, fontsize=9, fontname="helv", color=(0.35, 0.35, 0.35), align=1)

        if skip_first and i == 0:
            continue

        num = start_num + (i - 1 if skip_first else i)
        if fmt == "slash":
            label = f"{num} / {end_num}"
        elif fmt == "number_only":
            label = f"{num}"
        else:
            label = f"Page {num} of {end_num}"

        y0, y1 = (10, 28) if is_top else (h - 26, h - 8)
        align = 0 if position.endswith("left") else (2 if position.endswith("right") else 1)
        box = fitz.Rect(margin, y0, w - margin, y1)
        page.insert_textbox(box, label, fontsize=10, fontname="helv", color=(0.2, 0.2, 0.2), align=align)

    workdir = _make_workdir(bg)
    out_path = workdir / "numbered.pdf"
    doc.save(out_path, garbage=4, deflate=True)
    doc.close()
    return FileResponse(out_path, media_type="application/pdf", filename="numbered.pdf")


@router.post("/api/grayscale")
async def grayscale_pdf(request: Request, bg: BackgroundTasks):
    form = await request.form()
    uploads = _get_uploads(form)
    if not uploads:
        raise HTTPException(400, "Koi PDF file upload karein.")

    raw = await uploads[0].read()
    mode = str(form.get("mode", "high_contrast"))
    try:
        dpi_val = int(str(form.get("dpi", "150")).strip() or "150")
    except ValueError:
        dpi_val = 150
    dpi_val = max(72, min(220, dpi_val))

    try:
        src = fitz.open(stream=raw, filetype="pdf")
    except Exception:
        raise HTTPException(400, "Valid PDF file upload karein.")

    if len(src) > 100:
        src.close()
        raise HTTPException(400, "Free server par max 100 pages ek saath B&W convert kar sakte hain.")
    if len(src) > 35 and dpi_val > 150:
        dpi_val = 150

    lut = bytes(
        0 if v < 110 else (255 if v > 200 else int((v - 110) * 255 / 90))
        for v in range(256)
    )

    out_doc = fitz.open()
    for page in src:
        pix = page.get_pixmap(dpi=dpi_val, colorspace=fitz.csGRAY, alpha=False)
        if mode == "high_contrast":
            boosted = pix.samples.translate(lut)
            pix = fitz.Pixmap(fitz.csGRAY, pix.width, pix.height, boosted, 0)
            img_bytes = pix.tobytes("png")
        else:
            img_bytes = pix.tobytes("jpeg", jpg_quality=82)
        new_p = out_doc.new_page(width=page.rect.width, height=page.rect.height)
        new_p.insert_image(new_p.rect, stream=img_bytes)
        pix = None

    src.close()
    workdir = _make_workdir(bg)
    out_path = workdir / "black-and-white.pdf"
    out_doc.save(out_path, garbage=4, deflate=True)
    out_doc.close()
    return FileResponse(out_path, media_type="application/pdf", filename="black-and-white.pdf")


from fastapi.responses import JSONResponse, Response

_ICON_CACHE = {}


def _render_icon_png(size: int) -> bytes:
    if size in _ICON_CACHE:
        return _ICON_CACHE[size]
    doc = fitz.open()
    page = doc.new_page(width=size, height=size)
    page.draw_rect(fitz.Rect(0, 0, size, size), color=None, fill=(0.145, 0.388, 0.922))
    m = size * 0.20
    page.draw_rect(fitz.Rect(m, size * 0.14, size - m, size * 0.86), color=None, fill=(1, 1, 1))
    ribbon = fitz.Rect(m - size * 0.04, size * 0.48, size - m + size * 0.04, size * 0.72)
    page.draw_rect(ribbon, color=None, fill=(0.937, 0.267, 0.267))
    page.insert_textbox(
        fitz.Rect(ribbon.x0, ribbon.y0 + size * 0.03, ribbon.x1, ribbon.y1),
        "PDF",
        fontsize=size * 0.18,
        fontname="hebo",
        color=(1, 1, 1),
        align=1,
    )
    for idx, frac in enumerate((0.26, 0.34)):
        y = size * frac
        page.draw_line(
            fitz.Point(m + size * 0.08, y),
            fitz.Point(size - m - size * (0.08 if idx == 0 else 0.18), y),
            color=(0.78, 0.83, 0.94),
            width=max(2.0, size * 0.03),
        )
    pix = page.get_pixmap(dpi=72, alpha=False)
    data = pix.tobytes("png")
    doc.close()
    _ICON_CACHE[size] = data
    return data


@router.get("/icon-192.png")
def icon_192():
    return Response(content=_render_icon_png(192), media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@router.get("/icon-512.png")
def icon_512():
    return Response(content=_render_icon_png(512), media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@router.get("/manifest.json")
def pwa_manifest():
    return JSONResponse(
        {
            "name": "PDF Studio — 22-in-1 Private PDF Suite",
            "short_name": "PDF Studio",
            "description": "Fast, privacy-first 22-in-1 PDF web app.",
            "start_url": "/",
            "display": "standalone",
            "background_color": "#0f172a",
            "theme_color": "#2563eb",
            "icons": [
                {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
            ],
        },
        media_type="application/manifest+json",
    )


@router.get("/sw.js")
def pwa_sw():
    js = (
        "self.addEventListener('install', () => self.skipWaiting());\n"
        "self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));\n"
        "self.addEventListener('fetch', (e) => {\n"
        "  if (e.request.method !== 'GET' || e.request.url.includes('/api/')) return;\n"
        "  e.respondWith(fetch(e.request));\n"
        "});\n"
    )
    return Response(content=js, media_type="application/javascript")


import asyncio
import gc
import os

HEAVY_PATHS = {
    "/api/ocr",
    "/api/office-to-pdf",
    "/api/pdf-to-word",
    "/api/pdf-to-img",
    "/api/grayscale",
}
MAX_HEAVY_MB = int(os.getenv("MAX_HEAVY_MB", "15"))
MAX_HEAVY_BYTES = MAX_HEAVY_MB * 1024 * 1024


class HeavyJobGuardMiddleware:
    def __init__(self, app):
        self.app = app
        self.sem = asyncio.Semaphore(1)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "")
        if method != "POST" or path not in HEAVY_PATHS:
            await self.app(scope, receive, send)
            return

        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        cl = headers.get(b"content-length")
        if cl:
            try:
                if int(cl.decode("latin1")) > MAX_HEAVY_BYTES:
                    resp = JSONResponse(
                        {"detail": f"Heavy tool ke liye max limit {MAX_HEAVY_MB} MB hai (server RAM safety). Pehle Compress PDF try karein."},
                        status_code=413,
                    )
                    await resp(scope, receive, send)
                    return
            except ValueError:
                pass

        try:
            await asyncio.wait_for(self.sem.acquire(), timeout=2.5)
        except asyncio.TimeoutError:
            resp = JSONResponse(
                {"detail": "Server abhi ek heavy task (OCR/Convert) kar raha hai. 10-15 second baad dobara try karein."},
                status_code=503,
            )
            await resp(scope, receive, send)
            return

        try:
            await self.app(scope, receive, send)
        finally:
            self.sem.release()
            gc.collect()


import base64
import json as _json
import os as _os


def _hex_to_rgb(h: str):
    h = (h or "#111111").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        return (0.07, 0.07, 0.07)
    try:
        return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except ValueError:
        return (0.07, 0.07, 0.07)


def _int_to_hex(c) -> str:
    try:
        ci = int(c) & 0xFFFFFF
        return f"#{(ci >> 16) & 255:02x}{(ci >> 8) & 255:02x}{ci & 255:02x}"
    except Exception:
        return "#111111"


def _find_unicode_font(text: str):
    has_deva = any("\u0900" <= ch <= "\u097f" for ch in text)
    candidates = []
    if has_deva:
        candidates += [
            "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
            "/usr/share/fonts/noto/NotoSansDevanagari-Regular.ttf",
            "/usr/share/fonts/TTF/NotoSansDevanagari-Regular.ttf",
            "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
        ]
    candidates += [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/TTF/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/usr/share/fonts/noto/NotoSans-Regular.ttf",
    ]
    for fpath in candidates:
        if _os.path.isfile(fpath):
            return fpath
    return None


def _insert_styled_text(page, x: float, y: float, text: str, size: float, rgb, bold: bool = False):
    lines = text.splitlines() or [text]
    fpath = None if text.isascii() else _find_unicode_font(text)
    for idx, line in enumerate(lines):
        pt = fitz.Point(x, y + idx * size * 1.25)
        if line.isascii() or not fpath:
            fname = "hebo" if bold else "helv"
            page.insert_text(pt, line, fontsize=size, fontname=fname, color=rgb)
        else:
            page.insert_text(pt, line, fontsize=size, fontname="v2uni", fontfile=fpath, color=rgb)


def _safe_apply_redactions(page):
    img_none = getattr(fitz, "PDF_REDACT_IMAGE_NONE", 0)
    gfx_none = getattr(fitz, "PDF_REDACT_LINE_ART_NONE", 0)
    try:
        page.apply_redactions(images=img_none, graphics=gfx_none)
    except TypeError:
        try:
            page.apply_redactions(images=img_none)
        except TypeError:
            page.apply_redactions()


@router.post("/api/edit-text/extract")
async def edit_text_extract(request: Request):
    form = await request.form()
    uploads = _get_uploads(form)
    if not uploads:
        raise HTTPException(400, "Koi PDF file upload karein.")

    raw = await uploads[0].read()
    try:
        req_page = int(str(form.get("page", "0")).strip() or "0")
    except ValueError:
        req_page = 0

    try:
        doc = fitz.open(stream=raw, filetype="pdf")
    except Exception:
        raise HTTPException(400, "Valid PDF file upload karein.")

    total = len(doc)
    if total == 0:
        doc.close()
        raise HTTPException(400, "PDF khaali hai.")

    pno = max(0, min(total - 1, req_page))
    page = doc[pno]
    ox_page, oy_page = page.rect.x0, page.rect.y0
    pw, ph = page.rect.width, page.rect.height

    pix = page.get_pixmap(dpi=130, alpha=False)
    img_b64 = base64.b64encode(pix.tobytes("png")).decode("ascii")

    blocks = []
    data = page.get_text("dict")
    lid = 0
    for b in data.get("blocks", []):
        if b.get("type") != 0:
            continue
        for line in b.get("lines", []):
            spans = [s for s in line.get("spans", []) if s.get("text", "").strip()]
            if not spans:
                continue
            full_text = "".join(s.get("text", "") for s in line.get("spans", [])).strip()
            if not full_text:
                continue
            dom = max(spans, key=lambda s: len(s.get("text", "")))
            x0, y0, x1, y1 = line["bbox"]
            orig = spans[0].get("origin", (x0, y1 - dom.get("size", 11) * 0.22))
            font_name = str(dom.get("font", "")).lower()
            flags = int(dom.get("flags", 0))
            blocks.append({
                "id": f"p{pno}_l{lid}",
                "text": full_text,
                "bbox": [
                    round(x0 - ox_page, 2),
                    round(y0 - oy_page, 2),
                    round(x1 - ox_page, 2),
                    round(y1 - oy_page, 2),
                ],
                "origin": [round(orig[0] - ox_page, 2), round(orig[1] - oy_page, 2)],
                "size": round(float(dom.get("size", 11.0)), 1),
                "color": _int_to_hex(dom.get("color", 0)),
                "bold": ("bold" in font_name) or bool(flags & 16),
            })
            lid += 1

    doc.close()
    return JSONResponse({
        "page": pno,
        "page_count": total,
        "width": round(pw, 2),
        "height": round(ph, 2),
        "image": f"data:image/png;base64,{img_b64}",
        "blocks": blocks,
    })


@router.post("/api/edit-text/apply")
async def edit_text_apply(request: Request, bg: BackgroundTasks):
    form = await request.form()
    uploads = _get_uploads(form)
    if not uploads:
        raise HTTPException(400, "Koi PDF file upload karein.")

    raw = await uploads[0].read()
    find_text = str(form.get("find_text", "")).strip()
    replace_text = str(form.get("replace_text", ""))
    raw_edits = str(form.get("edits_json", "[]")).strip() or "[]"
    try:
        edits = _json.loads(raw_edits)
        if not isinstance(edits, list):
            edits = []
    except Exception:
        edits = []

    if not edits and not find_text:
        raise HTTPException(400, "Kam se kam 1 text edit karein, naya text jodein, ya Find & Replace bharein.")

    try:
        doc = fitz.open(stream=raw, filetype="pdf")
    except Exception:
        raise HTTPException(400, "Valid PDF file upload karein.")

    by_page = {}
    for ed in edits:
        if not isinstance(ed, dict):
            continue
        pno = int(ed.get("page", 0))
        if 0 <= pno < len(doc):
            by_page.setdefault(pno, []).append(ed)

    # 1. Visual edits (page by page: redact first, then draw text)
    for pno, pedits in by_page.items():
        page = doc[pno]
        ox_p, oy_p = page.rect.x0, page.rect.y0
        needs_redact = False

        for ed in pedits:
            kind = ed.get("type")
            if kind == "replace" and ed.get("bbox"):
                x0, y0, x1, y1 = [float(v) for v in ed["bbox"]]
                pad = 0.5 if (y1 - y0) > 4 else 0.0
                rect = fitz.Rect(x0 + ox_p, y0 + oy_p + pad, x1 + ox_p, y1 + oy_p - pad)
                fill = (1, 1, 1) if ed.get("bg_white") else False
                page.add_redact_annot(rect, fill=fill)
                needs_redact = True
            elif kind == "whiteout" and ed.get("bbox"):
                x0, y0, x1, y1 = [float(v) for v in ed["bbox"]]
                rect = fitz.Rect(x0 + ox_p, y0 + oy_p, x1 + ox_p, y1 + oy_p)
                page.add_redact_annot(rect, fill=(1, 1, 1))
                needs_redact = True

        if needs_redact:
            _safe_apply_redactions(page)

        for ed in pedits:
            kind = ed.get("type")
            size = max(5.0, min(96.0, float(ed.get("size", 11.0))))
            rgb = _hex_to_rgb(str(ed.get("color", "#111111")))
            bold = bool(ed.get("bold", False))

            if kind == "replace":
                new_text = str(ed.get("new_text", ""))
                if not new_text:
                    continue
                if ed.get("origin"):
                    tx, ty = float(ed["origin"][0]) + ox_p, float(ed["origin"][1]) + oy_p
                else:
                    x0, y0, x1, y1 = [float(v) for v in ed["bbox"]]
                    tx, ty = x0 + ox_p, y1 + oy_p - size * 0.22
                _insert_styled_text(page, tx, ty, new_text, size, rgb, bold=bold)
            elif kind == "add":
                new_text = str(ed.get("text", "")).strip()
                if not new_text:
                    continue
                tx = float(ed.get("x", 40)) + ox_p
                ty = float(ed.get("y", 40)) + oy_p
                if ed.get("bg_white"):
                    approx_w = max(40.0, len(max(new_text.splitlines(), key=len)) * size * 0.58 + 8)
                    approx_h = max(size * 1.3, len(new_text.splitlines()) * size * 1.25 + 4)
                    page.draw_rect(fitz.Rect(tx - 2, ty - 2, tx + approx_w, ty + approx_h), color=None, fill=(1, 1, 1))
                _insert_styled_text(page, tx, ty + size * 0.85, new_text, size, rgb, bold=bold)

    # 2. Optional Global Find & Replace across all pages
    if find_text:
        for page in doc:
            hits = page.search_for(find_text)
            if not hits:
                continue
            styles = []
            for r in hits:
                sz, rgb, bold = 11.0, (0.07, 0.07, 0.07), False
                orig = (r.x0, r.y1 - 2.2)
                d = page.get_text("dict", clip=r)
                for b in d.get("blocks", []):
                    for ln in b.get("lines", []):
                        for sp in ln.get("spans", []):
                            if sp.get("text", "").strip():
                                sz = float(sp.get("size", 11.0))
                                rgb = _hex_to_rgb(_int_to_hex(sp.get("color", 0)))
                                bold = ("bold" in str(sp.get("font", "")).lower()) or bool(int(sp.get("flags", 0)) & 16)
                                o = sp.get("origin")
                                orig = (r.x0, o[1] if o else r.y1 - sz * 0.22)
                                break
                styles.append((r, sz, rgb, bold, orig))
                page.add_redact_annot(r, fill=False)

            _safe_apply_redactions(page)
            if replace_text:
                for _, sz, rgb, bold, orig in styles:
                    _insert_styled_text(page, orig[0], orig[1], replace_text, sz, rgb, bold=bold)

    workdir = _make_workdir(bg)
    out_path = workdir / "edited.pdf"
    doc.save(out_path, garbage=4, deflate=True)
    doc.close()
    return FileResponse(out_path, media_type="application/pdf", filename="edited.pdf")


import re as _re
import shutil as _shutil
import tempfile as _tempfile
import time as _time
import uuid as _uuid
from pathlib import Path as _Path

STAGE_ROOT = _Path(_tempfile.gettempdir()) / "pdfstudio_staged"
STAGE_TTL_SEC = 900  # 15 minutes auto-expiry
MAX_STAGE_DIRS = 25


def _cleanup_expired_stages():
    if not STAGE_ROOT.exists():
        return
    now = _time.time()
    dirs = []
    for d in STAGE_ROOT.iterdir():
        if not d.is_dir():
            continue
        try:
            mtime = d.stat().st_mtime
            if now - mtime > STAGE_TTL_SEC:
                _shutil.rmtree(d, ignore_errors=True)
            else:
                dirs.append((mtime, d))
        except Exception:
            pass
    if len(dirs) > MAX_STAGE_DIRS:
        dirs.sort(key=lambda x: x[0])
        for _, old_d in dirs[:-MAX_STAGE_DIRS]:
            _shutil.rmtree(old_d, ignore_errors=True)


def _valid_stage_id(uid: str) -> bool:
    return bool(uid and _re.fullmatch(r"[0-9a-f]{24,40}", uid))


@router.post("/api/stage-upload")
async def stage_upload_files(request: Request):
    _cleanup_expired_stages()
    form = await request.form()
    uploads = _get_uploads(form)
    if not uploads:
        raise HTTPException(400, "Upload karne ke liye koi file nahi mili.")

    uid = _uuid.uuid4().hex
    stage_dir = STAGE_ROOT / uid
    stage_dir.mkdir(parents=True, exist_ok=True)

    meta = []
    total_bytes = 0
    try:
        for idx, up in enumerate(uploads):
            safe_name = (up.filename or f"file_{idx}.bin").replace("/", "_").replace("\\", "_").replace('"', "_")
            dst = stage_dir / f"{idx:03d}.bin"
            size = 0
            with open(dst, "wb") as fh:
                while True:
                    chunk = await up.read(262144)
                    if not chunk:
                        break
                    fh.write(chunk)
                    size += len(chunk)
            total_bytes += size
            meta.append({
                "idx": idx,
                "path": dst.name,
                "filename": safe_name,
                "content_type": getattr(up, "content_type", None) or "application/octet-stream",
                "size": size,
            })
        (stage_dir / "meta.json").write_text(_json.dumps({"files": meta}), encoding="utf-8")
    except Exception as e:
        _shutil.rmtree(stage_dir, ignore_errors=True)
        raise HTTPException(400, f"Stage upload error: {e}")

    return JSONResponse({
        "upload_id": uid,
        "count": len(meta),
        "total_bytes": total_bytes,
    })


@router.post("/api/stage-cleanup/{upload_id}")
@router.delete("/api/stage-cleanup/{upload_id}")
async def stage_cleanup(upload_id: str):
    if _valid_stage_id(upload_id):
        _shutil.rmtree(STAGE_ROOT / upload_id, ignore_errors=True)
    return JSONResponse({"ok": True})


class StagedUploadMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") != "POST":
            await self.app(scope, receive, send)
            return

        raw_headers = list(scope.get("headers", []))
        hdr_map = {k.lower(): v for k, v in raw_headers}
        uid_b = hdr_map.get(b"x-staged-id")
        map_b = hdr_map.get(b"x-staged-map")

        if not uid_b or not map_b:
            await self.app(scope, receive, send)
            return

        uid = uid_b.decode("latin1").strip()
        if not _valid_stage_id(uid):
            resp = JSONResponse({"detail": "Invalid upload session. File dobara select karein."}, status_code=410)
            await resp(scope, receive, send)
            return

        stage_dir = STAGE_ROOT / uid
        meta_file = stage_dir / "meta.json"
        if not meta_file.exists():
            resp = JSONResponse({"detail": "Uploaded file expire ho gayi hai, dobara upload ho rahi hai."}, status_code=410)
            await resp(scope, receive, send)
            return

        try:
            meta_files = _json.loads(meta_file.read_text(encoding="utf-8")).get("files", [])
            staged_map = _json.loads(map_b.decode("utf-8"))
        except Exception:
            resp = JSONResponse({"detail": "Upload metadata error."}, status_code=400)
            await resp(scope, receive, send)
            return

        ct = hdr_map.get(b"content-type", b"").decode("latin1")
        m = _re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', ct, _re.I)
        if not m:
            await self.app(scope, receive, send)
            return
        boundary = (m.group(1) or m.group(2)).encode("latin1")

        # Read the tiny incoming form fields body
        chunks = []
        while True:
            msg = await receive()
            if msg.get("type") == "http.request":
                body_part = msg.get("body", b"")
                if body_part:
                    chunks.append(body_part)
                if not msg.get("more_body", False):
                    break
            elif msg.get("type") == "http.disconnect":
                return
        raw_body = b"".join(chunks)

        closing_marker = b"--" + boundary + b"--"
        c_idx = raw_body.rfind(closing_marker)
        prefix = raw_body[:c_idx] if c_idx != -1 else raw_body
        if prefix and not prefix.endswith(b"\r\n"):
            prefix += b"\r\n"

        parts = []
        total_len = len(prefix)
        for item in staged_map:
            idx = int(item.get("idx", -1))
            field = str(item.get("field", "file")).replace('"', "_").replace("\r", "").replace("\n", "")
            if not (0 <= idx < len(meta_files)):
                continue
            mf = meta_files[idx]
            fpath = stage_dir / mf["path"]
            if not fpath.exists():
                resp = JSONResponse({"detail": "Staged file missing."}, status_code=410)
                await resp(scope, receive, send)
                return
            fname = str(mf["filename"]).replace('"', "_").replace("\r", "").replace("\n", "")
            ftype = str(mf.get("content_type") or "application/octet-stream").replace("\r", "").replace("\n", "")
            part_hdr = (
                b"--" + boundary + b"\r\n"
                + f'Content-Disposition: form-data; name="{field}"; filename="{fname}"\r\n'.encode("utf-8")
                + f"Content-Type: {ftype}\r\n\r\n".encode("utf-8")
            )
            fsize = fpath.stat().st_size
            parts.append((part_hdr, fpath))
            total_len += len(part_hdr) + fsize + 2

        closing_bytes = b"--" + boundary + b"--\r\n"
        total_len += len(closing_bytes)

        # Refresh stage TTL timestamp
        try:
            stage_dir.touch()
        except Exception:
            pass

        new_headers = [
            (k, v) for k, v in raw_headers
            if k.lower() not in (b"content-length", b"x-staged-id", b"x-staged-map")
        ]
        new_headers.append((b"content-length", str(total_len).encode("latin1")))
        new_scope = dict(scope)
        new_scope["headers"] = new_headers

        async def _body_gen():
            if prefix:
                yield prefix
            for part_hdr, fpath in parts:
                yield part_hdr
                with open(fpath, "rb") as fh:
                    while True:
                        buf = fh.read(262144)
                        if not buf:
                            break
                        yield buf
                yield b"\r\n"
            yield closing_bytes

        gen = _body_gen()
        done = False

        async def staged_receive():
            nonlocal done
            if not done:
                try:
                    chunk = await gen.__anext__()
                    return {"type": "http.request", "body": chunk, "more_body": True}
                except StopAsyncIteration:
                    done = True
                    return {"type": "http.request", "body": b"", "more_body": False}
            return await receive()

        await self.app(new_scope, staged_receive, send)


import base64 as _b64
import json as _json2
import shutil as _shutil2
import tempfile as _tempfile2
from pathlib import Path as _Path2
import fitz as _fitz2
from fastapi import BackgroundTasks as _BgTasks, HTTPException as _HTTPExc, Request as _Req
from fastapi.responses import FileResponse as _FileResp, JSONResponse as _JSONResp


async def _read_single_upload(form):
    up = form.get("file")
    if up is None or not hasattr(up, "read"):
        for _, v in form.multi_items():
            if hasattr(v, "read") and hasattr(v, "filename"):
                up = v
                break
    if up is None or not hasattr(up, "read"):
        raise _HTTPExc(status_code=400, detail="Koi PDF file upload nahi hui.")
    return await up.read()


@router.post("/api/inspect")
async def inspect_pdf(request: _Req):
    form = await request.form()
    data = await _read_single_upload(form)
    want_thumbs = str(form.get("thumbs") or "false").lower() == "true"

    try:
        doc = _fitz2.open(stream=data, filetype="pdf")
    except Exception as e:
        raise _HTTPExc(status_code=400, detail=f"PDF open nahi hui: {e}")

    try:
        meta = doc.metadata or {}
        clean_meta = {
            "title": meta.get("title") or "",
            "author": meta.get("author") or "",
            "subject": meta.get("subject") or "",
            "keywords": meta.get("keywords") or "",
        }
        pages = []
        if want_thumbs:
            for i, pg in enumerate(doc):
                scale = min(0.35, 180.0 / max(pg.rect.width, 1.0))
                pix = pg.get_pixmap(matrix=_fitz2.Matrix(scale, scale), alpha=False)
                jpg = pix.tobytes("jpeg", jpg_quality=65)
                b64 = _b64.b64encode(jpg).decode("ascii")
                pages.append({"index": i, "thumb": f"data:image/jpeg;base64,{b64}"})
                del pix
        return _JSONResp({"total": len(doc), "metadata": clean_meta, "pages": pages})
    finally:
        doc.close()


@router.post("/api/visual-organize")
async def visual_organize_pdf(request: _Req, bg: _BgTasks):
    form = await request.form()
    data = await _read_single_upload(form)
    plan_raw = form.get("plan")
    if not plan_raw:
        raise _HTTPExc(status_code=400, detail="Page plan missing hai.")
    try:
        plan = _json2.loads(str(plan_raw))
        if not isinstance(plan, list) or not plan:
            raise ValueError("Empty plan")
    except Exception:
        raise _HTTPExc(status_code=400, detail="Invalid page plan.")

    work = _Path2(_tempfile2.mkdtemp(prefix="pdfstudio_vorg_"))
    out_path = work / "visual_organized.pdf"
    try:
        with _fitz2.open(stream=data, filetype="pdf") as src:
            out = _fitz2.open()
            try:
                for item in plan:
                    idx = int(item.get("page", -1))
                    rot = int(item.get("rotate", 0)) % 360
                    if 0 <= idx < len(src):
                        out.insert_pdf(src, from_page=idx, to_page=idx)
                        if rot:
                            pg = out[-1]
                            pg.set_rotation((pg.rotation + rot) % 360)
                if len(out) == 0:
                    raise _HTTPExc(status_code=400, detail="Kam se kam ek page rakhna zaroori hai.")
                out.save(out_path, garbage=4, deflate=True)
            finally:
                out.close()
        bg.add_task(_shutil2.rmtree, work, True)
        return _FileResp(out_path, filename="visual_organized.pdf", media_type="application/pdf")
    except _HTTPExc:
        _shutil2.rmtree(work, ignore_errors=True)
        raise
    except Exception as e:
        _shutil2.rmtree(work, ignore_errors=True)
        raise _HTTPExc(status_code=400, detail=f"Visual organize error: {e}")


@router.post("/api/layout")
async def layout_pdf(request: _Req, bg: _BgTasks):
    form = await request.form()
    data = await _read_single_upload(form)
    mode = str(form.get("layout_mode") or "a4").strip().lower()

    work = _Path2(_tempfile2.mkdtemp(prefix="pdfstudio_layout_"))
    out_path = work / f"layout_{mode}.pdf"
    try:
        with _fitz2.open(stream=data, filetype="pdf") as src:
            out = _fitz2.open()
            try:
                if mode == "grayscale":
                    for pg in src:
                        pix = pg.get_pixmap(dpi=150, colorspace=_fitz2.csGRAY, alpha=False)
                        jpg = pix.tobytes("jpeg", jpg_quality=80)
                        npg = out.new_page(width=pg.rect.width, height=pg.rect.height)
                        npg.insert_image(npg.rect, stream=jpg)
                        del pix
                elif mode == "2up":
                    w, h = 842.0, 595.0  # A4 Landscape
                    m, g = 18.0, 14.0
                    cw = (w - 2 * m - g) / 2.0
                    slots = [
                        _fitz2.Rect(m, m, m + cw, h - m),
                        _fitz2.Rect(m + cw + g, m, w - m, h - m),
                    ]
                    for i in range(0, len(src), 2):
                        npg = out.new_page(width=w, height=h)
                        for j in range(2):
                            if i + j < len(src):
                                npg.show_pdf_page(slots[j], src, i + j, keep_proportion=True)
                elif mode == "4up":
                    w, h = 595.0, 842.0  # A4 Portrait
                    m, g = 18.0, 14.0
                    cw = (w - 2 * m - g) / 2.0
                    ch = (h - 2 * m - g) / 2.0
                    slots = [
                        _fitz2.Rect(m, m, m + cw, m + ch),
                        _fitz2.Rect(m + cw + g, m, w - m, m + ch),
                        _fitz2.Rect(m, m + ch + g, m + cw, h - m),
                        _fitz2.Rect(m + cw + g, m + ch + g, w - m, h - m),
                    ]
                    for i in range(0, len(src), 4):
                        npg = out.new_page(width=w, height=h)
                        for j in range(4):
                            if i + j < len(src):
                                npg.show_pdf_page(slots[j], src, i + j, keep_proportion=True)
                else:
                    # Standard A4 Fit (keeps portrait/landscape orientation)
                    m = 18.0
                    for i, pg in enumerate(src):
                        is_land = pg.rect.width > pg.rect.height
                        w, h = (842.0, 595.0) if is_land else (595.0, 842.0)
                        npg = out.new_page(width=w, height=h)
                        npg.show_pdf_page(_fitz2.Rect(m, m, w - m, h - m), src, i, keep_proportion=True)
                out.save(out_path, garbage=4, deflate=True)
            finally:
                out.close()
        bg.add_task(_shutil2.rmtree, work, True)
        return _FileResp(out_path, filename=f"layout_{mode}.pdf", media_type="application/pdf")
    except Exception as e:
        _shutil2.rmtree(work, ignore_errors=True)
        raise _HTTPExc(status_code=400, detail=f"Layout error: {e}")

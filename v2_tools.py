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

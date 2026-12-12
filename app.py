import base64
import json
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import List

import fitz  # PyMuPDF
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

app = FastAPI(title="PDF Studio")


def make_workdir(bg: BackgroundTasks) -> Path:
    tmpdir = Path(tempfile.mkdtemp(prefix="pdfstudio_"))
    bg.add_task(shutil.rmtree, tmpdir, True)
    return tmpdir


def cleanup_now(tmpdir: Path):
    shutil.rmtree(tmpdir, ignore_errors=True)


async def save_upload(upload: UploadFile, dest: Path) -> Path:
    data = await upload.read()
    dest.write_bytes(data)
    return dest


def parse_pages(spec: str, total: int) -> List[int]:
    if not spec or not spec.strip():
        return list(range(total))
    result = []
    for chunk in spec.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "-" in chunk:
            parts = chunk.split("-", 1)
            if parts[0].isdigit() and parts[1].isdigit():
                start = max(1, int(parts[0]))
                end = min(total, int(parts[1]))
                if start <= end:
                    result.extend(range(start - 1, end))
        elif chunk.isdigit():
            p = int(chunk)
            if 1 <= p <= total:
                result.append(p - 1)
    if not result:
        raise HTTPException(status_code=400, detail="Valid page numbers dalein (jaise: 1-3, 5)")
    return result


def fmt_size(num_bytes: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num_bytes < 1024:
            return f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024
    return f"{num_bytes:.1f} TB"


def get_libreoffice_bin() -> str:
    lo = shutil.which("libreoffice") or shutil.which("soffice")
    if not lo:
        raise HTTPException(status_code=400, detail="LibreOffice install nahi mila.")
    return lo


@app.get("/", response_class=HTMLResponse)
async def home():
    html_path = Path(__file__).parent / "index.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


# ---------------- PHASE 1: CORE 8 TOOLS ----------------

@app.post("/api/merge")
async def merge_pdfs(bg: BackgroundTasks, files: List[UploadFile] = File(...)):
    if len(files) < 2:
        raise HTTPException(status_code=400, detail="Merge ke liye kam se kam 2 PDF files chunein.")
    work = make_workdir(bg)
    try:
        out_doc = fitz.open()
        for idx, f in enumerate(files):
            in_path = await save_upload(f, work / f"in_{idx}.pdf")
            with fitz.open(in_path) as src:
                out_doc.insert_pdf(src)
        out_path = work / "merged.pdf"
        out_doc.save(out_path, garbage=3, deflate=True)
        out_doc.close()
        return FileResponse(
            out_path,
            filename="merged.pdf",
            media_type="application/pdf",
            headers={"X-Info": f"{len(files)} files merged ({fmt_size(out_path.stat().st_size)})"},
        )
    except HTTPException:
        cleanup_now(work)
        raise
    except Exception as e:
        cleanup_now(work)
        raise HTTPException(status_code=400, detail=f"PDF merge error: {e}")


@app.post("/api/split")
async def split_pdf(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    pages: str = Form(""),
    mode: str = Form("single"),
):
    work = make_workdir(bg)
    try:
        in_path = await save_upload(file, work / "input.pdf")
        with fitz.open(in_path) as src:
            indices = parse_pages(pages, len(src))
            if mode == "zip":
                zip_path = work / "split_pages.zip"
                with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                    for idx in indices:
                        single = fitz.open()
                        single.insert_pdf(src, from_page=idx, to_page=idx)
                        p_file = work / f"page_{idx + 1:03d}.pdf"
                        single.save(p_file)
                        single.close()
                        zf.write(p_file, arcname=p_file.name)
                return FileResponse(
                    zip_path,
                    filename="split_pages.zip",
                    media_type="application/zip",
                    headers={"X-Info": f"{len(indices)} alag PDF pages ZIP mein ready hain"},
                )
            else:
                out_doc = fitz.open()
                for idx in indices:
                    out_doc.insert_pdf(src, from_page=idx, to_page=idx)
                out_path = work / "extracted.pdf"
                out_doc.save(out_path, garbage=3, deflate=True)
                out_doc.close()
                return FileResponse(
                    out_path,
                    filename="extracted.pdf",
                    media_type="application/pdf",
                    headers={"X-Info": f"{len(indices)} pages extract kiye gaye"},
                )
    except HTTPException:
        cleanup_now(work)
        raise
    except Exception as e:
        cleanup_now(work)
        raise HTTPException(status_code=400, detail=f"Split error: {e}")


@app.post("/api/compress")
async def compress_pdf(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    level: str = Form("medium"),
):
    work = make_workdir(bg)
    try:
        in_path = await save_upload(file, work / "input.pdf")
        orig_size = in_path.stat().st_size
        out_path = work / "compressed.pdf"

        cfg_map = {
            "low": {"preset": "/printer", "dpi": 200, "mono": 300, "qf": 0.50, "jq": 80},
            "medium": {"preset": "/ebook", "dpi": 120, "mono": 200, "qf": 0.90, "jq": 60},
            "high": {"preset": "/screen", "dpi": 85, "mono": 150, "qf": 1.40, "jq": 40},
        }
        cfg = cfg_map.get(level, cfg_map["medium"])
        candidates = []

        # Pass 1: Ghostscript with forced JPEG re-compression & downsampling
        gs_bin = shutil.which("gs")
        if gs_bin:
            gs_out = work / "gs_out.pdf"
            distiller = (
                f"<</ColorImageDict <</QFactor {cfg['qf']} /Blend 1 /HSamples [2 1 1 2] /VSamples [2 1 1 2]>> "
                f"/GrayImageDict <</QFactor {cfg['qf']} /Blend 1 /HSamples [2 1 1 2] /VSamples [2 1 1 2]>>>> setdistillerparams"
            )
            cmd = [
                gs_bin,
                "-sDEVICE=pdfwrite",
                "-dCompatibilityLevel=1.4",
                f"-dPDFSETTINGS={cfg['preset']}",
                "-dNOPAUSE",
                "-dQUIET",
                "-dBATCH",
                "-dDetectDuplicateImages=true",
                "-dCompressFonts=true",
                "-dSubsetFonts=true",
                "-dPassThroughJPEGImages=false",
                "-dDownsampleColorImages=true",
                "-dDownsampleGrayImages=true",
                "-dDownsampleMonoImages=true",
                "-dColorImageDownsampleType=/Bicubic",
                "-dGrayImageDownsampleType=/Bicubic",
                "-dColorImageDownsampleThreshold=1.0",
                "-dGrayImageDownsampleThreshold=1.0",
                "-dMonoImageDownsampleThreshold=1.0",
                f"-dColorImageResolution={cfg['dpi']}",
                f"-dGrayImageResolution={cfg['dpi']}",
                f"-dMonoImageResolution={cfg['mono']}",
                "-dAutoFilterColorImages=false",
                "-dAutoFilterGrayImages=false",
                "-dColorImageFilter=/DCTEncode",
                "-dGrayImageFilter=/DCTEncode",
                f"-sOutputFile={gs_out}",
                "-c",
                distiller,
                "-f",
                str(in_path),
            ]
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if res.returncode == 0 and gs_out.exists() and gs_out.stat().st_size > 0:
                candidates.append(gs_out)

        # Pass 2: PyMuPDF image rewrite backup (if GS missing or saved < 20%)
        best_so_far = min((c.stat().st_size for c in candidates), default=orig_size)
        if not candidates or best_so_far > orig_size * 0.80:
            fitz_out = work / "fitz_out.pdf"
            try:
                with fitz.open(in_path) as doc:
                    if hasattr(doc, "rewrite_images"):
                        doc.rewrite_images(
                            dpi_threshold=cfg["dpi"],
                            dpi_target=cfg["dpi"],
                            quality=cfg["jq"],
                            lossy=True,
                            lossless=True,
                            bitonal=False,
                            color=True,
                            gray=True,
                        )
                    doc.save(fitz_out, garbage=4, deflate=True, clean=True)
                if fitz_out.exists() and fitz_out.stat().st_size > 0:
                    candidates.append(fitz_out)
            except Exception:
                pass

        best_path = in_path
        best_size = orig_size
        for cand in candidates:
            sz = cand.stat().st_size
            if 0 < sz < best_size:
                best_path = cand
                best_size = sz

        shutil.copyfile(best_path, out_path)

        new_size = out_path.stat().st_size
        saved_pct = max(0, round((1 - (new_size / max(orig_size, 1))) * 100))
        info = f"{fmt_size(orig_size)} -> {fmt_size(new_size)} ({saved_pct}% kam hua)"

        return FileResponse(
            out_path,
            filename="compressed.pdf",
            media_type="application/pdf",
            headers={"X-Info": info},
        )
    except Exception as e:
        cleanup_now(work)
        raise HTTPException(status_code=400, detail=f"Compress error: {e}")


@app.post("/api/img-to-pdf")
async def images_to_pdf(bg: BackgroundTasks, files: List[UploadFile] = File(...)):
    if not files:
        raise HTTPException(status_code=400, detail="Kam se kam ek image chunein.")
    work = make_workdir(bg)
    try:
        out_doc = fitz.open()
        for idx, f in enumerate(files):
            ext = Path(f.filename or "img.png").suffix or ".png"
            img_path = await save_upload(f, work / f"img_{idx}{ext}")
            with fitz.open(img_path) as img:
                pdf_bytes = img.convert_to_pdf()
                with fitz.open("pdf", pdf_bytes) as img_pdf:
                    out_doc.insert_pdf(img_pdf)
        out_path = work / "images_combined.pdf"
        out_doc.save(out_path, garbage=3, deflate=True)
        out_doc.close()
        return FileResponse(
            out_path,
            filename="images_combined.pdf",
            media_type="application/pdf",
            headers={"X-Info": f"{len(files)} images ko PDF mein badla gaya"},
        )
    except Exception as e:
        cleanup_now(work)
        raise HTTPException(status_code=400, detail=f"Image conversion error: {e}")


@app.post("/api/pdf-to-img")
async def pdf_to_images(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    dpi: int = Form(150),
):
    work = make_workdir(bg)
    try:
        dpi = max(72, min(300, dpi))
        in_path = await save_upload(file, work / "input.pdf")
        zip_path = work / "pdf_images.zip"
        with fitz.open(in_path) as doc, zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            count = len(doc)
            for idx, page in enumerate(doc):
                pix = page.get_pixmap(dpi=dpi)
                img_file = work / f"page_{idx + 1:03d}.png"
                pix.save(img_file)
                zf.write(img_file, arcname=img_file.name)
        return FileResponse(
            zip_path,
            filename="pdf_images.zip",
            media_type="application/zip",
            headers={"X-Info": f"{count} pages ko {dpi} DPI PNG mein export kiya gaya"},
        )
    except Exception as e:
        cleanup_now(work)
        raise HTTPException(status_code=400, detail=f"PDF to Image error: {e}")


@app.post("/api/organize")
async def organize_pdf(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    rotate_angle: int = Form(0),
    rotate_pages: str = Form(""),
    delete_pages: str = Form(""),
):
    work = make_workdir(bg)
    try:
        in_path = await save_upload(file, work / "input.pdf")
        out_path = work / "organized.pdf"
        with fitz.open(in_path) as doc:
            total = len(doc)
            if rotate_angle in (90, 180, 270):
                r_targets = parse_pages(rotate_pages, total)
                for idx in r_targets:
                    page = doc[idx]
                    page.set_rotation((page.rotation + rotate_angle) % 360)

            if delete_pages.strip():
                del_targets = sorted(set(parse_pages(delete_pages, total)), reverse=True)
                if len(del_targets) >= len(doc):
                    raise HTTPException(status_code=400, detail="Saare pages delete nahi kar sakte.")
                for idx in del_targets:
                    doc.delete_page(idx)

            doc.save(out_path, garbage=3, deflate=True)
            final_pages = len(doc)
        return FileResponse(
            out_path,
            filename="organized.pdf",
            media_type="application/pdf",
            headers={"X-Info": f"Updated PDF ready ({final_pages} pages)"},
        )
    except HTTPException:
        cleanup_now(work)
        raise
    except Exception as e:
        cleanup_now(work)
        raise HTTPException(status_code=400, detail=f"Organize error: {e}")


@app.post("/api/security")
async def security_pdf(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    action: str = Form("protect"),
    password: str = Form(...),
):
    if not password:
        raise HTTPException(status_code=400, detail="Password dalna zaroori hai.")
    work = make_workdir(bg)
    try:
        in_path = await save_upload(file, work / "input.pdf")
        with fitz.open(in_path) as doc:
            if action == "protect":
                out_path = work / "protected.pdf"
                perms = int(fitz.PDF_PERM_ACCESSIBILITY | fitz.PDF_PERM_PRINT | fitz.PDF_PERM_COPY)
                doc.save(
                    out_path,
                    encryption=fitz.PDF_ENCRYPT_AES_256,
                    owner_pw=password,
                    user_pw=password,
                    permissions=perms,
                )
                return FileResponse(
                    out_path,
                    filename="protected.pdf",
                    media_type="application/pdf",
                    headers={"X-Info": "AES-256 password encryption lag gaya"},
                )
            else:
                if doc.is_encrypted and not doc.authenticate(password):
                    raise HTTPException(status_code=400, detail="Galat password! Sahi password dalein.")
                out_path = work / "unlocked.pdf"
                doc.save(out_path)
                return FileResponse(
                    out_path,
                    filename="unlocked.pdf",
                    media_type="application/pdf",
                    headers={"X-Info": "PDF password hata diya gaya"},
                )
    except HTTPException:
        cleanup_now(work)
        raise
    except Exception as e:
        cleanup_now(work)
        raise HTTPException(status_code=400, detail=f"Security error: {e}")


@app.post("/api/watermark")
async def watermark_pdf(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    text: str = Form(""),
    page_numbers: bool = Form(False),
):
    if not text.strip() and not page_numbers:
        raise HTTPException(status_code=400, detail="Watermark text likhein ya Page Numbers ON karein.")
    work = make_workdir(bg)
    try:
        in_path = await save_upload(file, work / "input.pdf")
        out_path = work / "stamped.pdf"
        with fitz.open(in_path) as doc:
            total = len(doc)
            for idx, page in enumerate(doc):
                rect = page.rect
                if text.strip():
                    wm_box = fitz.Rect(24, rect.height * 0.44, rect.width - 24, rect.height * 0.56)
                    page.insert_textbox(
                        wm_box,
                        text.strip(),
                        fontsize=34,
                        color=(0.55, 0.55, 0.55),
                        fill_opacity=0.35,
                        align=fitz.TEXT_ALIGN_CENTER,
                    )
                if page_numbers:
                    num_box = fitz.Rect(0, rect.height - 34, rect.width, rect.height - 12)
                    page.insert_textbox(
                        num_box,
                        f"Page {idx + 1} of {total}",
                        fontsize=10,
                        color=(0.3, 0.3, 0.3),
                        align=fitz.TEXT_ALIGN_CENTER,
                    )
            doc.save(out_path, garbage=3, deflate=True)
        return FileResponse(
            out_path,
            filename="stamped.pdf",
            media_type="application/pdf",
            headers={"X-Info": "Watermark / Page numbers apply ho gaye"},
        )
    except HTTPException:
        cleanup_now(work)
        raise
    except Exception as e:
        cleanup_now(work)
        raise HTTPException(status_code=400, detail=f"Watermark error: {e}")


# ---------------- PHASE 2: PRO 4 TOOLS ----------------

@app.post("/api/office-to-pdf")
async def office_to_pdf(bg: BackgroundTasks, file: UploadFile = File(...)):
    work = make_workdir(bg)
    try:
        lo_bin = get_libreoffice_bin()
        orig_name = Path(file.filename or "document.docx")
        in_path = await save_upload(file, work / f"input{orig_name.suffix or '.docx'}")
        lo_profile = work / "lo_profile"
        lo_profile.mkdir()

        cmd = [
            lo_bin,
            "--headless",
            f"-env:UserInstallation={lo_profile.as_uri()}",
            "--convert-to",
            "pdf",
            "--outdir",
            str(work),
            str(in_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        out_path = work / f"{in_path.stem}.pdf"
        if res.returncode != 0 or not out_path.exists():
            raise HTTPException(status_code=400, detail=f"Conversion fail hua: {res.stderr.strip() or 'Unsupported file'}")

        dl_name = f"{orig_name.stem}.pdf"
        return FileResponse(
            out_path,
            filename=dl_name,
            media_type="application/pdf",
            headers={"X-Info": f"{orig_name.name} -> PDF ready ({fmt_size(out_path.stat().st_size)})"},
        )
    except HTTPException:
        cleanup_now(work)
        raise
    except Exception as e:
        cleanup_now(work)
        raise HTTPException(status_code=400, detail=f"Office to PDF error: {e}")


@app.post("/api/pdf-to-word")
async def pdf_to_word(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    out_format: str = Form("docx"),
):
    work = make_workdir(bg)
    try:
        orig_stem = Path(file.filename or "document.pdf").stem
        in_path = await save_upload(file, work / "input.pdf")

        if out_format == "txt":
            text_parts = []
            with fitz.open(in_path) as doc:
                for i, page in enumerate(doc):
                    text_parts.append(f"--- Page {i + 1} ---\n{page.get_text('text').strip()}")
            out_path = work / f"{orig_stem}.txt"
            out_path.write_text("\n\n".join(text_parts), encoding="utf-8")
            return FileResponse(
                out_path,
                filename=f"{orig_stem}.txt",
                media_type="text/plain",
                headers={"X-Info": f"Plain text extract ho gaya ({fmt_size(out_path.stat().st_size)})"},
            )

        lo_bin = get_libreoffice_bin()
        lo_profile = work / "lo_profile"
        lo_profile.mkdir()
        cmd = [
            lo_bin,
            "--headless",
            f"-env:UserInstallation={lo_profile.as_uri()}",
            "--infilter=writer_pdf_import",
            "--convert-to",
            "docx",
            "--outdir",
            str(work),
            str(in_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        out_path = work / "input.docx"
        if res.returncode != 0 or not out_path.exists():
            raise HTTPException(status_code=400, detail=f"Word conversion fail hua: {res.stderr.strip()}")

        return FileResponse(
            out_path,
            filename=f"{orig_stem}.docx",
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"X-Info": f"Editable Word (.docx) ready ({fmt_size(out_path.stat().st_size)})"},
        )
    except HTTPException:
        cleanup_now(work)
        raise
    except Exception as e:
        cleanup_now(work)
        raise HTTPException(status_code=400, detail=f"PDF to Word error: {e}")


@app.post("/api/ocr")
async def ocr_tool(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    lang: str = Form("eng+hin"),
    output_type: str = Form("pdf"),
):
    tess_bin = shutil.which("tesseract")
    if not tess_bin:
        raise HTTPException(
            status_code=400,
            detail="Tesseract install nahi hai. Terminal mein chalayein: sudo pacman -S tesseract tesseract-data-eng tesseract-data-hin",
        )

    allowed_langs = {"eng", "hin", "eng+hin"}
    if lang not in allowed_langs:
        lang = "eng+hin"

    work = make_workdir(bg)
    try:
        orig_name = Path(file.filename or "scan.pdf")
        ext = orig_name.suffix.lower() or ".pdf"
        in_path = await save_upload(file, work / f"input{ext}")

        page_images: List[Path] = []
        if ext == ".pdf":
            with fitz.open(in_path) as doc:
                for idx, page in enumerate(doc):
                    pix = page.get_pixmap(dpi=200)
                    img_file = work / f"ocr_page_{idx + 1:03d}.png"
                    pix.save(img_file)
                    page_images.append(img_file)
        else:
            page_images.append(in_path)

        if not page_images:
            raise HTTPException(status_code=400, detail="File mein koi valid page nahi mila.")

        if output_type == "txt":
            extracted = []
            for idx, img in enumerate(page_images):
                res = subprocess.run(
                    [tess_bin, str(img), "stdout", "-l", lang],
                    capture_output=True,
                    text=True,
                )
                if res.returncode != 0:
                    raise HTTPException(status_code=400, detail=f"OCR error: {res.stderr.strip()}")
                extracted.append(f"--- Page {idx + 1} ---\n{res.stdout.strip()}")

            out_path = work / f"{orig_name.stem}_ocr.txt"
            out_path.write_text("\n\n".join(extracted), encoding="utf-8")
            return FileResponse(
                out_path,
                filename=f"{orig_name.stem}_ocr.txt",
                media_type="text/plain",
                headers={"X-Info": f"{len(page_images)} page(s) ka OCR text ready ({lang})"},
            )
        else:
            merged = fitz.open()
            for idx, img in enumerate(page_images):
                out_base = work / f"ocr_out_{idx:03d}"
                res = subprocess.run(
                    [tess_bin, str(img), str(out_base), "-l", lang, "pdf"],
                    capture_output=True,
                    text=True,
                )
                pdf_piece = Path(f"{out_base}.pdf")
                if res.returncode != 0 or not pdf_piece.exists():
                    raise HTTPException(status_code=400, detail=f"OCR PDF error: {res.stderr.strip()}")
                with fitz.open(pdf_piece) as src:
                    merged.insert_pdf(src)

            out_path = work / f"{orig_name.stem}_searchable.pdf"
            merged.save(out_path, garbage=3, deflate=True)
            merged.close()
            return FileResponse(
                out_path,
                filename=f"{orig_name.stem}_searchable.pdf",
                media_type="application/pdf",
                headers={"X-Info": f"Searchable PDF ready ({len(page_images)} pages, {lang})"},
            )
    except HTTPException:
        cleanup_now(work)
        raise
    except Exception as e:
        cleanup_now(work)
        raise HTTPException(status_code=400, detail=f"OCR error: {e}")


@app.post("/api/sign")
async def sign_pdf(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    sig_image: UploadFile = File(...),
    page_mode: str = Form("last"),
    custom_page: str = Form(""),
    position: str = Form("bottom-right"),
    width_pct: int = Form(22),
):
    work = make_workdir(bg)
    try:
        in_path = await save_upload(file, work / "input.pdf")
        sig_ext = Path(sig_image.filename or "sig.png").suffix or ".png"
        sig_path = await save_upload(sig_image, work / f"sig{sig_ext}")

        with fitz.open(sig_path) as simg:
            sw = max(1.0, simg[0].rect.width)
            sh = max(1.0, simg[0].rect.height)
        aspect = sh / sw

        width_pct = max(10, min(50, width_pct))
        out_path = work / "signed.pdf"

        with fitz.open(in_path) as doc:
            total = len(doc)
            if page_mode == "first":
                targets = [0]
            elif page_mode == "last":
                targets = [total - 1]
            elif page_mode == "all":
                targets = list(range(total))
            else:
                targets = parse_pages(custom_page, total)

            margin = 36.0
            for idx in targets:
                page = doc[idx]
                pr = page.rect
                w = pr.width * (width_pct / 100.0)
                h = w * aspect
                if h > pr.height * 0.25:
                    h = pr.height * 0.25
                    w = h / aspect

                if position == "bottom-right":
                    x0, y0 = pr.width - w - margin, pr.height - h - margin
                elif position == "bottom-left":
                    x0, y0 = margin, pr.height - h - margin
                elif position == "bottom-center":
                    x0, y0 = (pr.width - w) / 2, pr.height - h - margin
                elif position == "top-right":
                    x0, y0 = pr.width - w - margin, margin
                else:
                    x0, y0 = (pr.width - w) / 2, (pr.height - h) / 2

                rect = fitz.Rect(x0, y0, x0 + w, y0 + h)
                page.insert_image(rect, filename=str(sig_path), keep_proportion=True, overlay=True)

            doc.save(out_path, garbage=3, deflate=True)

        return FileResponse(
            out_path,
            filename="signed.pdf",
            media_type="application/pdf",
            headers={"X-Info": f"Signature {len(targets)} page(s) par apply ho gaya"},
        )
    except HTTPException:
        cleanup_now(work)
        raise
    except Exception as e:
        cleanup_now(work)
        raise HTTPException(status_code=400, detail=f"Sign PDF error: {e}")


# ---------------- PHASE 3: VISUAL ORGANIZER, LAYOUT & METADATA ----------------



@app.post("/api/metadata")
async def metadata_pdf(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    mode: str = Form("edit"),
    title: str = Form(""),
    author: str = Form(""),
    subject: str = Form(""),
    keywords: str = Form(""),
):
    work = make_workdir(bg)
    try:
        in_path = await save_upload(file, work / "input.pdf")
        out_path = work / "metadata_updated.pdf"
        with fitz.open(in_path) as doc:
            if mode == "wipe":
                doc.set_metadata({})
                try:
                    doc.del_xml_metadata()
                except Exception:
                    pass
                info_msg = "Saara hidden metadata clean kar diya gaya"
            else:
                cur = doc.metadata or {}
                cur["title"] = title.strip()
                cur["author"] = author.strip()
                cur["subject"] = subject.strip()
                cur["keywords"] = keywords.strip()
                doc.set_metadata(cur)
                info_msg = "PDF metadata update ho gaya"
            doc.save(out_path, garbage=4, deflate=True)
        return FileResponse(
            out_path,
            filename="metadata_updated.pdf",
            media_type="application/pdf",
            headers={"X-Info": info_msg},
        )
    except Exception as e:
        cleanup_now(work)
        raise HTTPException(status_code=400, detail=f"Metadata error: {e}")

from pro_tools import router as pro_router
app.include_router(pro_router)

from security import setup_production
setup_production(app)

from v2_tools import router as v2_router
app.include_router(v2_router)

from v2_tools import HeavyJobGuardMiddleware
app.add_middleware(HeavyJobGuardMiddleware)

from v2_tools import StagedUploadMiddleware
app.add_middleware(StagedUploadMiddleware)

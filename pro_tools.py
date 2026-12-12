import difflib
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import List

import fitz
from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

router = APIRouter()


def _workdir(bg: BackgroundTasks) -> Path:
    d = Path(tempfile.mkdtemp(prefix="pdfstudio_pro_"))
    bg.add_task(shutil.rmtree, d, True)
    return d


def _cleanup(d: Path):
    shutil.rmtree(d, ignore_errors=True)


async def _save(upload: UploadFile, dest: Path) -> Path:
    dest.write_bytes(await upload.read())
    return dest


def _fnum(val: str, default: float = 0.0) -> float:
    try:
        return float(val.strip()) if val and val.strip() else default
    except ValueError:
        return default


@router.post("/api/redact")
async def redact_pdf(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    terms: str = Form(...),
):
    keywords = [t.strip() for t in terms.split(",") if t.strip()]
    if not keywords:
        raise HTTPException(status_code=400, detail="Kam se kam ek word ya number likhein (comma se alag karein).")
    work = _workdir(bg)
    try:
        in_path = await _save(file, work / "input.pdf")
        out_path = work / "redacted.pdf"
        hits = 0
        img_flag = getattr(fitz, "PDF_REDACT_IMAGE_NONE", 0)
        with fitz.open(in_path) as doc:
            for page in doc:
                found = False
                for kw in keywords:
                    for rect in page.search_for(kw):
                        page.add_redact_annot(rect, fill=(0, 0, 0))
                        hits += 1
                        found = True
                if found:
                    page.apply_redactions(images=img_flag)
            if hits == 0:
                raise HTTPException(
                    status_code=400,
                    detail="Yeh text PDF mein nahi mila. Agar yeh scanned photo PDF hai toh pehle Offline OCR chalayein.",
                )
            doc.save(out_path, garbage=4, deflate=True)
        return FileResponse(
            out_path,
            filename="redacted.pdf",
            media_type="application/pdf",
            headers={"X-Info": f"{hits} jagah sensitive text permanently hide ho gaya"},
        )
    except HTTPException:
        _cleanup(work)
        raise
    except Exception as e:
        _cleanup(work)
        raise HTTPException(status_code=400, detail=f"Redact error: {e}")


@router.post("/api/crop")
async def crop_pdf(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    mode: str = Form("manual"),
    top: str = Form("5"),
    bottom: str = Form("5"),
    left: str = Form("5"),
    right: str = Form("5"),
):
    work = _workdir(bg)
    try:
        in_path = await _save(file, work / "input.pdf")
        out_path = work / "cropped.pdf"
        t = max(0.0, min(40.0, _fnum(top, 0.0)))
        b = max(0.0, min(40.0, _fnum(bottom, 0.0)))
        l = max(0.0, min(40.0, _fnum(left, 0.0)))
        r = max(0.0, min(40.0, _fnum(right, 0.0)))

        with fitz.open(in_path) as doc:
            cropped_pages = 0
            for page in doc:
                cb = page.cropbox
                if mode == "auto":
                    boxes = [fitz.Rect(blk[:4]) for blk in page.get_text("blocks")]
                    for img in page.get_image_info():
                        ir = fitz.Rect(img["bbox"])
                        if ir.width < page.rect.width * 0.98 or ir.height < page.rect.height * 0.98:
                            boxes.append(ir)
                    if boxes:
                        u = boxes[0]
                        for bx in boxes[1:]:
                            u |= bx
                        u = (u * page.derotation_matrix) + (-12, -12, 12, 12)
                        u &= cb
                        if u.width > 30 and u.height > 30:
                            page.set_cropbox(u)
                            cropped_pages += 1
                else:
                    if l + r >= 90 or t + b >= 90:
                        raise HTTPException(status_code=400, detail="Crop percentage bahut zyada hai (total < 90% rakhein).")
                    w, h = cb.width, cb.height
                    new_box = fitz.Rect(
                        cb.x0 + w * (l / 100.0),
                        cb.y0 + h * (t / 100.0),
                        cb.x1 - w * (r / 100.0),
                        cb.y1 - h * (b / 100.0),
                    )
                    page.set_cropbox(new_box)
                    cropped_pages += 1
            doc.save(out_path, garbage=3, deflate=True)
        return FileResponse(
            out_path,
            filename="cropped.pdf",
            media_type="application/pdf",
            headers={"X-Info": f"{cropped_pages} pages crop/trim ho gaye"},
        )
    except HTTPException:
        _cleanup(work)
        raise
    except Exception as e:
        _cleanup(work)
        raise HTTPException(status_code=400, detail=f"Crop error: {e}")


@router.post("/api/flatten")
async def flatten_repair_pdf(
    bg: BackgroundTasks,
    file: UploadFile = File(...),
    mode: str = Form("flatten"),
    dpi: str = Form("150"),
):
    work = _workdir(bg)
    try:
        in_path = await _save(file, work / "input.pdf")
        out_path = work / f"{mode}d.pdf"
        if mode == "repair":
            gs = shutil.which("gs")
            if gs:
                subprocess.run(
                    [
                        gs, "-o", str(out_path), "-sDEVICE=pdfwrite",
                        "-dPDFSETTINGS=/prepress", "-dNOPAUSE", "-dQUIET", "-dBATCH", str(in_path),
                    ],
                    check=True,
                )
            else:
                with fitz.open(in_path) as doc:
                    doc.save(out_path, garbage=4, deflate=True, clean=True)
            info = "PDF structure clean aur repair ho gaya"
        else:
            d = max(100, min(300, int(_fnum(dpi, 150))))
            out_doc = fitz.open()
            with fitz.open(in_path) as src:
                count = len(src)
                for page in src:
                    pix = page.get_pixmap(dpi=d, alpha=False)
                    with fitz.open(stream=pix.tobytes("jpeg", jpg_quality=88), filetype="jpeg") as im:
                        with fitz.open("pdf", im.convert_to_pdf()) as ipdf:
                            out_doc.insert_pdf(ipdf)
            out_doc.save(out_path, garbage=3, deflate=True)
            out_doc.close()
            info = f"{count} pages permanently flatten (lock) ho gaye ({d} DPI)"
        return FileResponse(
            out_path,
            filename=f"{mode}.pdf",
            media_type="application/pdf",
            headers={"X-Info": info},
        )
    except Exception as e:
        _cleanup(work)
        raise HTTPException(status_code=400, detail=f"Flatten/Repair error: {e}")


@router.post("/api/compare")
async def compare_pdfs(bg: BackgroundTasks, files: List[UploadFile] = File(...)):
    if len(files) != 2:
        raise HTTPException(status_code=400, detail="Compare karne ke liye exactly 2 PDF files select karein.")
    work = _workdir(bg)
    try:
        p1 = await _save(files[0], work / "doc1.pdf")
        p2 = await _save(files[1], work / "doc2.pdf")
        lines1, lines2 = [], []
        with fitz.open(p1) as d1:
            for i, p in enumerate(d1):
                lines1.append(f"=== Page {i + 1} ===")
                lines1.extend(p.get_text("text").splitlines())
        with fitz.open(p2) as d2:
            for i, p in enumerate(d2):
                lines2.append(f"=== Page {i + 1} ===")
                lines2.extend(p.get_text("text").splitlines())

        n1 = files[0].filename or "File 1.pdf"
        n2 = files[1].filename or "File 2.pdf"
        html = difflib.HtmlDiff(wrapcolumn=75).make_file(lines1, lines2, fromdesc=n1, todesc=n2)
        out_path = work / "pdf_diff_report.html"
        out_path.write_text(html, encoding="utf-8")
        return FileResponse(
            out_path,
            filename="pdf_diff_report.html",
            media_type="text/html",
            headers={"X-Info": f"Comparison report ready ({n1} vs {n2})"},
        )
    except HTTPException:
        _cleanup(work)
        raise
    except Exception as e:
        _cleanup(work)
        raise HTTPException(status_code=400, detail=f"Compare error: {e}")

import uuid
import subprocess
from pathlib import Path

import aiofiles
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

app = FastAPI(title="Universal Converter")

UPLOAD_DIR = Path("/tmp/converter/uploads")
OUTPUT_DIR = Path("/tmp/converter/outputs")
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

AUDIO_EXTS  = {"mp3", "wav", "flac", "ogg", "m4a", "aac", "opus", "wma"}
VIDEO_EXTS  = {"mp4", "avi", "mkv", "mov", "webm", "wmv", "flv", "m4v"}
IMAGE_EXTS  = {"jpg", "jpeg", "png", "gif", "bmp", "tiff", "tif", "webp", "ico", "svg"}
OFFICE_EXTS = {"doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "odp", "rtf"}
MARKUP_EXTS = {"md", "rst", "html", "txt", "epub"}

OUTPUT_FORMATS = {
    "audio":  ["mp3", "wav", "flac", "ogg", "m4a", "aac", "opus"],
    "video":  ["mp4", "avi", "mkv", "mov", "webm", "gif", "mp3", "wav", "flac", "ogg", "m4a", "aac", "opus"],
    "image":  ["jpg", "png", "gif", "bmp", "tiff", "webp", "pdf", "ico"],
    "pdf":    ["jpg", "png", "gif", "bmp", "tiff", "webp"],
    "office": ["pdf", "docx", "odt", "xlsx", "ods", "pptx", "odp", "html", "txt"],
    "markup": ["html", "docx", "odt", "md", "rst", "txt", "epub", "pdf"],
}


def get_category(ext: str) -> str:
    ext = ext.lower().lstrip(".")
    if ext in AUDIO_EXTS:  return "audio"
    if ext in VIDEO_EXTS:  return "video"
    if ext in IMAGE_EXTS:  return "image"
    if ext == "pdf":       return "pdf"
    if ext in OFFICE_EXTS: return "office"
    if ext in MARKUP_EXTS: return "markup"
    return "unknown"


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def ffmpeg(src: Path, dst: Path) -> None:
    r = run(["ffmpeg", "-y", "-i", str(src), str(dst)])
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-3000:])


def imagemagick(src: Path, dst: Path) -> None:
    r = run(["convert", str(src), str(dst)])
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-3000:])


def libreoffice(src: Path, dst_ext: str, out_dir: Path) -> Path:
    r = run(
        ["soffice", "--headless", "--norestore",
         "--convert-to", dst_ext, "--outdir", str(out_dir), str(src)],
        cwd=str(out_dir),
    )
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout)[-3000:])
    out = out_dir / f"{src.stem}.{dst_ext}"
    if not out.exists():
        matches = list(out_dir.glob(f"*.{dst_ext}"))
        if matches:
            return matches[0]
        raise RuntimeError(f"LibreOffice produced no output ({dst_ext})")
    return out


def pandoc(src: Path, dst: Path) -> None:
    r = run(["pandoc", str(src), "-o", str(dst)])
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-3000:])


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/formats")
def formats(ext: str = ""):
    if not ext:
        return OUTPUT_FORMATS
    cat = get_category(ext)
    return {"category": cat, "output_formats": OUTPUT_FORMATS.get(cat, [])}


@app.post("/convert")
async def convert(
    file: UploadFile = File(...),
    target_format: str = Form(...),
):
    src_ext  = Path(file.filename).suffix.lstrip(".").lower()
    dst_ext  = target_format.lower().lstrip(".")
    category = get_category(src_ext)

    if category == "unknown":
        raise HTTPException(400, f"Unsupported input format: .{src_ext}")

    allowed = OUTPUT_FORMATS.get(category, [])
    if dst_ext not in allowed:
        raise HTTPException(400, f"Cannot convert .{src_ext} to .{dst_ext}")

    job_id = uuid.uuid4().hex
    up_dir  = UPLOAD_DIR / job_id
    out_dir = OUTPUT_DIR / job_id
    up_dir.mkdir()
    out_dir.mkdir()

    src_path = up_dir / file.filename
    async with aiofiles.open(src_path, "wb") as f:
        await f.write(await file.read())

    stem     = Path(file.filename).stem
    dst_path = out_dir / f"{stem}.{dst_ext}"

    try:
        if category in ("audio", "video"):
            ffmpeg(src_path, dst_path)

        elif category in ("image", "pdf"):
            imagemagick(src_path, dst_path)

        elif category == "office":
            dst_path = libreoffice(src_path, dst_ext, out_dir)

        elif category == "markup":
            if dst_ext == "pdf":
                # markup → docx → pdf (avoids needing LaTeX)
                tmp_docx = out_dir / f"{stem}.docx"
                pandoc(src_path, tmp_docx)
                dst_path = libreoffice(tmp_docx, "pdf", out_dir)
            else:
                pandoc(src_path, dst_path)

        if not dst_path.exists():
            raise HTTPException(500, "Conversion produced no output file")

        return FileResponse(
            path=str(dst_path),
            filename=dst_path.name,
            media_type="application/octet-stream",
        )

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(500, f"Conversion failed: {exc}") from exc


# Mount static last so API routes take priority
app.mount("/", StaticFiles(directory="static", html=True), name="static")

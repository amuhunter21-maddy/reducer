import os
import logging
import math
import shutil
import subprocess
import tempfile
import zipfile
import zlib
from io import BytesIO
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from PIL import Image, ImageOps
from starlette.background import BackgroundTask

logger = logging.getLogger("docuflex")

app = FastAPI(title="DocuFlex API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        os.getenv(
            "FRONTEND_ORIGIN",
            "https://docuflex-woad.vercel.app"
        ),
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[
        "X-Original-Bytes",
        "X-Output-Bytes",
        "X-Target-Reached",
        "X-Output-Filename",
    ],
)

MAX_UPLOAD = 50 * 1024 * 1024
MAX_UNZIPPED = 250 * 1024 * 1024
MAX_IMAGES = 100
MAX_IMAGE_PIXELS = 60_000_000

MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
LEGACY_CONVERSION = {".doc": "docx", ".xls": "xlsx", ".ppt": "pptx"}
SUPPORTED = set(MEDIA_TYPES) | set(LEGACY_CONVERSION)
MEDIA_FOLDERS = ("word/media/", "xl/media/", "ppt/media/")
RASTER_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}

# Both ladders run from best quality to smallest size.
# PDF: (image DPI, JPEG QFactor; lower QFactor = better). None = images kept lossless.
PDF_LEVELS = [
    None,
    (300, 0.15),
    (225, 0.25),
    (170, 0.40),
    (150, 0.76),
    (110, 0.90),
    (90, 1.10),
    (72, 1.30),
    (55, 1.80),
    (40, 2.40),
]

# Office: (JPEG/WebP quality, longest image side, PNG colours). None = repack only.
OFFICE_LEVELS = [
    None,
    (95, None, 256),
    (90, 3200, 256),
    (85, 2600, 256),
    (80, 2200, 192),
    (75, 1800, 160),
    (70, 1600, 128),
    (65, 1400, 96),
    (60, 1200, 64),
    (55, 1000, 48),
    (50, 900, 32),
    (45, 800, 24),
    (40, 700, 16),
]


# ---------------------------------------------------------------- helpers

def find_executable(names, fallbacks):
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return next((str(p) for p in fallbacks if Path(p).is_file()), None)


def find_ghostscript():
    fallbacks = []
    for root in (Path(r"C:\Program Files\gs"), Path(r"C:\Program Files (x86)\gs")):
        if root.is_dir():
            # Sort numerically so that gs10 ranks above gs9.
            versions = sorted(
                root.glob("gs*"),
                key=lambda p: [int(n) if n.isdigit() else 0 for n in p.name[2:].split(".")],
                reverse=True,
            )
            for folder in versions:
                fallbacks += [folder / "bin" / "gswin64c.exe", folder / "bin" / "gswin32c.exe"]
    return find_executable(("gswin64c", "gswin32c", "gs"), fallbacks)


def find_libreoffice():
    return find_executable(
        ("soffice", "libreoffice"),
        (
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ),
    )


def cleanup_temp(directory: str):
    shutil.rmtree(directory, ignore_errors=True)


def target_in_bytes(value: float, unit: str) -> int:
    unit = unit.strip().upper()
    if not math.isfinite(value) or value <= 0 or unit not in ("KB", "MB"):
        raise HTTPException(400, "Enter a valid target size in KB or MB.")
    result = int(value * (1024 if unit == "KB" else 1024 * 1024))
    if result <= 0:
        raise HTTPException(400, "Target size is too small.")
    return result


def save_upload(upload: UploadFile, destination: Path, limit: int = MAX_UPLOAD) -> int:
    total = 0
    with destination.open("wb") as out:
        while chunk := upload.file.read(1024 * 1024):
            total += len(chunk)
            if total > limit:
                raise HTTPException(413, "Maximum upload size is 50 MB.")
            out.write(chunk)
    if total == 0:
        raise HTTPException(400, "The uploaded file is empty.")
    return total


def search_levels(source: Path, temp: Path, target: int, levels, build):
    """Binary-search a quality ladder for the gentlest level that fits the target.

    Needs about 4 builds instead of one per level. Returns (path, size, reached).
    If nothing fits, returns the smallest file seen, which may be the original.
    """
    smallest = (source.stat().st_size, source)
    best_fit = None
    built_any = False
    low, high = 0, len(levels) - 1

    while low <= high:
        middle = (low + high) // 2
        candidate = temp / f"candidate_{middle}{source.suffix.lower()}"
        size = None
        if build(source, candidate, levels[middle]):
            size = candidate.stat().st_size
            built_any = True
            if size < smallest[0]:
                smallest = (size, candidate)

        if size is not None and size <= target:
            best_fit = (size, candidate)
            high = middle - 1  # try to keep more quality
        else:
            low = middle + 1  # compress harder

    if not built_any:
        raise HTTPException(
            422, "The file could not be processed. It may be damaged or password protected."
        )
    size, path = best_fit or smallest
    return path, size, best_fit is not None


# ---------------------------------------------------------------- PDF

def run_ghostscript(executable: str, source: Path, output: Path, level) -> bool:
    command = [
        executable,
        "-dSAFER", "-dBATCH", "-dNOPAUSE", "-dQUIET", "-dPDFSTOPONERROR",
        "-sDEVICE=pdfwrite",
        "-dCompatibilityLevel=1.5",
        "-dAutoRotatePages=/None",
        "-dDetectDuplicateImages=true",
        "-dAutoFilterColorImages=false",
        "-dAutoFilterGrayImages=false",
        f"-sOutputFile={output}",
    ]
    distiller = []

    if level is None:
        command += [
            "-dColorImageFilter=/FlateEncode",
            "-dGrayImageFilter=/FlateEncode",
            "-dDownsampleColorImages=false",
            "-dDownsampleGrayImages=false",
            "-dDownsampleMonoImages=false",
        ]
    else:
        dpi, qfactor = level
        command += [
            "-dPassThroughJPEGImages=false",
            "-dPassThroughJPXImages=false",
            "-dColorImageFilter=/DCTEncode",
            "-dGrayImageFilter=/DCTEncode",
        ]
        # Black-and-white scans are mostly text, so they keep a higher DPI.
        for kind, resolution in (("Color", dpi), ("Gray", dpi), ("Mono", max(dpi * 2, 150))):
            command += [
                f"-dDownsample{kind}Images=true",
                f"-d{kind}ImageResolution={resolution}",
                f"-d{kind}ImageDownsampleThreshold=1.0",
            ]
        command += ["-dColorImageDownsampleType=/Bicubic", "-dGrayImageDownsampleType=/Bicubic"]
        settings = f"<< /QFactor {qfactor} /Blend 1 /HSamples [2 1 1 2] /VSamples [2 1 1 2] >>"
        distiller = ["-c", f"<< /ColorImageDict {settings} /GrayImageDict {settings} >> setdistillerparams"]

    command += [*distiller, "-f", str(source)]
    try:
        subprocess.run(command, check=True, timeout=240, capture_output=True)
    except (subprocess.SubprocessError, OSError) as exc:
        logger.warning("Ghostscript failed at level %s: %s", level, exc)
        return False
    return output.is_file() and output.stat().st_size > 0


def compress_pdf(source: Path, temp: Path, target_bytes: int):
    executable = find_ghostscript()
    if not executable:
        raise HTTPException(
            503,
            "Ghostscript was not found. Install it or check its Windows installation path, "
            "then restart the backend.",
        )

    def build(src, out, level):
        return run_ghostscript(executable, src, out, level)

    return search_levels(source, temp, target_bytes, PDF_LEVELS, build)


# ---------------------------------------------------------------- Office

def optimize_image_bytes(data: bytes, quality: int, max_side, png_colors: int) -> bytes:
    """Re-encode one embedded image. Returns the input if it cannot be improved safely.

    Pixels are never rotated: the EXIF orientation tag is kept exactly as it was, so the
    picture displays the same way it did before.
    """
    try:
        with Image.open(BytesIO(data)) as image:
            if getattr(image, "is_animated", False):
                return data  # re-saving would drop every frame but the first

            fmt = image.format
            if fmt not in ("JPEG", "PNG", "WEBP"):
                return data
            if fmt == "PNG" and image.mode.startswith(("I", "F")):
                return data  # 16-bit images would be clipped

            original_mode = image.mode
            keep = {k: image.info[k] for k in ("icc_profile", "exif", "dpi") if image.info.get(k)}
            image.load()

            if image.mode in ("P", "1", "PA") or "transparency" in image.info:
                image = image.convert("RGBA")  # required for a clean resize
            if max_side and max(image.size) > max_side:
                image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

            output = BytesIO()
            if fmt == "JPEG":
                if image.mode not in ("RGB", "L", "CMYK"):
                    image = image.convert("RGB")
                image.save(
                    output, "JPEG", quality=quality, optimize=True, progressive=True,
                    subsampling=2, **keep,
                )
            elif fmt == "PNG":
                reduce_palette = png_colors < 256 or original_mode == "P"
                if reduce_palette and image.mode in ("RGB", "RGBA", "LA"):
                    if image.mode == "LA":
                        image = image.convert("RGBA")
                        keep.pop("icc_profile", None)  # a grey profile is invalid for RGB
                    method = (
                        Image.Quantize.FASTOCTREE if image.mode == "RGBA"
                        else Image.Quantize.MEDIANCUT
                    )
                    image = image.quantize(colors=png_colors, method=method)
                image.save(output, "PNG", optimize=True, **keep)
            else:
                image.save(output, "WEBP", quality=quality, method=4, **keep)

        result = output.getvalue()
        return result if len(result) < len(data) else data
    except Exception:
        logger.warning("Kept an embedded image unchanged", exc_info=True)
        return data


def build_ooxml_candidate(source: Path, output: Path, settings) -> bool:
    with zipfile.ZipFile(source) as zin, zipfile.ZipFile(output, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item)
            if (
                settings
                and item.filename.startswith(MEDIA_FOLDERS)
                and Path(item.filename).suffix.lower() in RASTER_EXTENSIONS
            ):
                data = optimize_image_bytes(data, *settings)
            zout.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return True


def optimize_office_document(source: Path, temp: Path, target_bytes: int):
    invalid = HTTPException(
        400,
        "This is not a valid, unencrypted Office document. "
        "Open it in Word, Excel or PowerPoint and save it again.",
    )
    if not zipfile.is_zipfile(source):
        raise invalid
    try:
        with zipfile.ZipFile(source) as package:
            if sum(item.file_size for item in package.infolist()) > MAX_UNZIPPED:
                raise HTTPException(413, "The document expands beyond the 250 MB processing limit.")
        return search_levels(source, temp, target_bytes, OFFICE_LEVELS, build_ooxml_candidate)
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError):
        raise invalid


def convert_legacy_office(source: Path, temp: Path, extension: str):
    office = find_libreoffice()
    if not office:
        raise HTTPException(
            503,
            "Legacy .doc, .xls and .ppt files need LibreOffice. Install LibreOffice, then restart "
            "DocuFlex. Modern .docx, .xlsx and .pptx files do not need it.",
        )

    output_ext = LEGACY_CONVERSION[extension]
    conversion_dir = temp / "converted"
    conversion_dir.mkdir()
    command = [
        office,
        # A private profile lets several conversions run at the same time.
        f"-env:UserInstallation={(temp / 'lo_profile').as_uri()}",
        "--headless",
        "--convert-to", output_ext,
        "--outdir", str(conversion_dir),
        str(source),
    ]
    try:
        subprocess.run(command, check=True, timeout=180, capture_output=True)
    except (subprocess.SubprocessError, OSError):
        logger.exception("LibreOffice conversion failed")
        raise HTTPException(500, "LibreOffice could not convert this legacy file.")

    converted = conversion_dir / f"{source.stem}.{output_ext}"
    if not converted.is_file():
        raise HTTPException(500, "LibreOffice did not produce the converted Office document.")
    return converted, f".{output_ext}"


# ---------------------------------------------------------------- routes
# Routes are plain "def" so FastAPI runs them in a thread pool. Compression is
# blocking work and would freeze the whole server inside an "async def".

@app.get("/health")
def health():
    gs = find_ghostscript()
    return {
        "ok": True,
        "ghostscript_available": gs is not None,
        "ghostscript_path": gs,
        "libreoffice_available": find_libreoffice() is not None,
    }


@app.post("/resize-document")
def resize_document(
    file: UploadFile = File(...),
    target_size: float = Form(...),
    unit: str = Form("KB"),
):
    target_bytes = target_in_bytes(target_size, unit)
    original_name = Path((file.filename or "").replace("\\", "/")).name
    if not original_name:
        raise HTTPException(400, "Choose a document first.")

    extension = Path(original_name).suffix.lower()
    if extension not in SUPPORTED:
        raise HTTPException(415, "Supported formats: PDF, DOCX, DOC, XLSX, XLS, PPTX and PPT.")

    temp_dir = tempfile.mkdtemp(prefix="docuflex_resize_")
    temp = Path(temp_dir)
    try:
        source = temp / f"upload{extension}"
        original_size = save_upload(file, source)

        if extension in LEGACY_CONVERSION:
            source, extension = convert_legacy_office(source, temp, extension)

        if source.stat().st_size <= target_bytes:
            output, output_size, reached = source, source.stat().st_size, True
        elif extension == ".pdf":
            output, output_size, reached = compress_pdf(source, temp, target_bytes)
        else:
            output, output_size, reached = optimize_office_document(source, temp, target_bytes)

        output_name = f"{Path(original_name).stem}_resized{extension}"
        return FileResponse(
            path=output,
            media_type=MEDIA_TYPES[extension],
            filename=output_name,
            background=BackgroundTask(cleanup_temp, temp_dir),
            headers={
                "X-Original-Bytes": str(original_size),
                "X-Output-Bytes": str(output_size),
                "X-Target-Reached": str(reached).lower(),
                # HTTP headers cannot carry Hindi, emoji, etc. Decode with decodeURIComponent.
                "X-Output-Filename": quote(output_name, safe=" ()[]-_.,"),
            },
        )
    except BaseException:
        cleanup_temp(temp_dir)
        raise
    finally:
        file.file.close()


def load_page(path: Path) -> Image.Image:
    """Open one image upright, as RGB, with transparency flattened onto white."""
    with Image.open(path) as opened:
        if opened.width * opened.height > MAX_IMAGE_PIXELS:
            raise ValueError("image has too many pixels")
        image = ImageOps.exif_transpose(opened)
        if image.mode.startswith("I;16"):
            image = image.point(lambda value: value / 256).convert("L")
        if "A" in image.getbands() or "transparency" in image.info:
            image = image.convert("RGBA")
            page = Image.new("RGB", image.size, "white")
            page.paste(image, mask=image.getchannel("A"))
            return page
        return image.convert("RGB")


@app.post("/images-to-pdf")
def images_to_pdf(files: list[UploadFile] = File(...)):
    if not files:
        raise HTTPException(400, "Upload at least one image.")
    if len(files) > MAX_IMAGES:
        raise HTTPException(413, f"Upload at most {MAX_IMAGES} images at once.")

    temp_dir = tempfile.mkdtemp(prefix="docuflex_images_")
    temp = Path(temp_dir)
    output = temp / "images-to-pdf.pdf"
    try:
        remaining = MAX_UPLOAD
        # One page in memory at a time.
        for index, upload in enumerate(files):
            source = temp / f"image_{index}"
            remaining -= save_upload(upload, source, limit=remaining)
            try:
                with load_page(source) as page:
                    page.save(output, "PDF", append=index > 0, resolution=150.0, quality=92)
            except Exception:
                logger.warning("Could not add image to PDF", exc_info=True)
                raise HTTPException(400, f"Unsupported, damaged or oversized image: {upload.filename}")
            source.unlink()

        return FileResponse(
            path=output,
            media_type="application/pdf",
            filename="images-to-pdf.pdf",
            background=BackgroundTask(cleanup_temp, temp_dir),
        )
    except BaseException:
        cleanup_temp(temp_dir)
        raise
    finally:
        for upload in files:
            upload.file.close()
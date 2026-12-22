"""Turn an upload (or pasted text) into material for the model."""
import base64
import io
import logging
import os
import zipfile
from dataclasses import dataclass

from docx import Document
from docx.table import Table
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pypdf import PdfReader

log = logging.getLogger(__name__)

# Vercel rejects request bodies over 4.5 MB before the app sees them.
MAX_UPLOAD_MB = 4 if os.getenv("VERCEL") else 20
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
MAX_TEXT_CHARS = 200_000  # roughly 50k tokens, well inside the free tier per request
MIN_TEXT_CHARS = 300
INLINE_PDF_MAX_BYTES = 10 * 1024 * 1024  # base64 adds a third
INLINE_PDF_MAX_PAGES = 100
MAX_PDF_PAGES = 1500
MAX_ZIP_UNCOMPRESSED = 200 * 1024 * 1024
SEGMENTS = 10

ALLOWED_EXTENSIONS = (".pdf", ".pptx", ".docx", ".txt", ".md")
LONG_NOTICE = (
    "This material is very long, so evenly spaced excerpts from across the whole "
    "of it were used rather than every page."
)


class ExtractionError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


@dataclass
class Material:
    text: str = ""
    pdf_base64: str = None
    filename: str = None
    notice: str = None


def cap_text(text):
    """Cap very long text by sampling evenly spaced excerpts, so that the end of
    the document is covered as well as the start."""
    if len(text) <= MAX_TEXT_CHARS:
        return text, None
    size = MAX_TEXT_CHARS // SEGMENTS
    step = (len(text) - size) / (SEGMENTS - 1)
    parts = [text[round(i * step): round(i * step) + size] for i in range(SEGMENTS)]
    return "\n\n[...]\n\n".join(parts), LONG_NOTICE


def _clean(text):
    # NULs and lone surrogates break databases and JSON encoding.
    text = text.replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")
    lines = [line.rstrip() for line in text.splitlines()]
    out = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def _check_zip(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            total = sum(info.file_size for info in archive.infolist())
    except zipfile.BadZipFile:
        raise ExtractionError("That file is damaged or is not really the type its name says.") from None
    if total > MAX_ZIP_UNCOMPRESSED:
        raise ExtractionError("That file is too large once unpacked. Please upload a smaller one.")


def _docx_text(data):
    _check_zip(data)
    document = Document(io.BytesIO(data))
    parts = []
    for block in document.iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                parts.append(" | ".join(cell.text.strip() for cell in row.cells))
        else:
            parts.append(block.text)
    return "\n".join(parts)


def _shape_text(shapes, parts):
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            _shape_text(shape.shapes, parts)
        elif shape.has_text_frame:
            parts.append(shape.text_frame.text)
        elif getattr(shape, "has_table", False):
            for row in shape.table.rows:
                parts.append(" | ".join(cell.text.strip() for cell in row.cells))


def _pptx_text(data):
    _check_zip(data)
    presentation = Presentation(io.BytesIO(data))
    slides = []
    for number, slide in enumerate(presentation.slides, 1):
        parts = []
        _shape_text(slide.shapes, parts)
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                parts.append("Speaker notes: " + notes)
        body = "\n".join(p for p in parts if p.strip())
        if body:
            slides.append(f"Slide {number}:\n{body}")
    return "\n\n".join(slides)


def _pdf_material(data):
    reader = PdfReader(io.BytesIO(data))
    encrypted = reader.is_encrypted
    if encrypted and not reader.decrypt(""):
        raise ExtractionError("That PDF is password protected. Remove the password and try again.")
    pages = len(reader.pages)
    if pages == 0:
        raise ExtractionError("That PDF has no pages.")

    # Small PDFs go to the model as they are, so figures, tables and scans are read.
    if not encrypted and len(data) <= INLINE_PDF_MAX_BYTES and pages <= INLINE_PDF_MAX_PAGES:
        return Material(pdf_base64=base64.b64encode(data).decode("ascii"))

    texts = []
    for index in range(min(pages, MAX_PDF_PAGES)):
        try:
            texts.append(reader.pages[index].extract_text() or "")
        except Exception as exc:  # one broken page should not sink the file
            log.info("Skipped an unreadable PDF page: %s", type(exc).__name__)
    text = _clean("\n\n".join(texts))
    if len(text) < MIN_TEXT_CHARS:
        raise ExtractionError(
            "Hardly any text could be read from that PDF. It may be scanned images; "
            f"scans work if the PDF is under {INLINE_PDF_MAX_BYTES // (1024 * 1024)} MB "
            f"and {INLINE_PDF_MAX_PAGES} pages."
        )
    text, notice = cap_text(text)
    if pages > MAX_PDF_PAGES:
        notice = f"Only the first {MAX_PDF_PAGES} pages of this PDF were used. {notice or ''}".strip()
    return Material(text=text, notice=notice)


def from_text(text):
    text = _clean(text or "")
    if len(text) < MIN_TEXT_CHARS:
        raise ExtractionError(
            f"That is too little material to set good questions on. Provide at least "
            f"{MIN_TEXT_CHARS} characters of text."
        )
    text, notice = cap_text(text)
    return Material(text=text, notice=notice)


def from_upload(storage):
    """`storage` is a werkzeug FileStorage with a filename."""
    filename = os.path.basename((storage.filename or "").replace("\\", "/")).strip()
    extension = os.path.splitext(filename)[1].lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise ExtractionError("Unsupported file type. Use PDF, PowerPoint (.pptx), Word (.docx), .txt or .md.")
    data = storage.read(MAX_UPLOAD_BYTES + 1)
    if not data:
        raise ExtractionError("That file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ExtractionError(f"That file is larger than {MAX_UPLOAD_MB} MB.")

    try:
        if extension == ".pdf":
            material = _pdf_material(data)
        else:
            if extension == ".docx":
                text = _docx_text(data)
            elif extension == ".pptx":
                text = _pptx_text(data)
            elif data.startswith((b"\xff\xfe", b"\xfe\xff")):
                text = data.decode("utf-16", "replace")
            else:
                if b"\x00" in data[:4096]:
                    raise ExtractionError("That does not look like a text file.")
                try:
                    text = data.decode("utf-8-sig")
                except UnicodeDecodeError:
                    text = data.decode("cp1252", "replace")
            material = from_text(text)
    except ExtractionError:
        raise
    except Exception as exc:  # parsers raise many types on damaged files
        log.info("Could not read an upload: %s", type(exc).__name__)
        raise ExtractionError("That file could not be read. It may be damaged.") from None

    material.filename = "".join(c for c in filename if c.isprintable())[-200:]
    return material

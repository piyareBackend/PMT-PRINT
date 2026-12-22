"""Document type verification and metadata. Extension names are never trusted alone."""
from pathlib import Path
import hashlib, zipfile

ALLOWED = {".pdf",".png",".jpg",".jpeg",".webp",".doc",".docx",".pptx",".xlsx",".txt"}
SIGNATURES = {
    ".png": b"\x89PNG\r\n\x1a\n",
    ".jpg": b"\xff\xd8\xff",
    ".jpeg": b"\xff\xd8\xff",
    ".doc": bytes.fromhex("D0CF11E0A1B11AE1"),
}

class InvalidDocument(ValueError):
    pass

def inspect_document(path: str | Path, filename: str) -> dict:
    path=Path(path)
    ext=Path(filename).suffix.lower()
    if ext not in ALLOWED:
        raise InvalidDocument("Unsupported format. Use PDF, PNG, JPG, WebP, DOC, DOCX, PPTX, XLSX or TXT.")
    if not path.is_file() or path.stat().st_size == 0:
        raise InvalidDocument("The uploaded file is empty or unavailable.")
    with path.open("rb") as f:
        head=f.read(32)
    mime="application/octet-stream"
    pages=None
    if ext==".pdf":
        if not head.startswith(b"%PDF-"):
            raise InvalidDocument("This file does not contain a valid PDF header.")
        try:
            from pypdf import PdfReader
            reader=PdfReader(str(path),strict=True)
            if reader.is_encrypted:
                raise InvalidDocument("Password-protected PDFs are not supported.")
            pages=len(reader.pages)
            if pages<1 or pages>2000:
                raise InvalidDocument("PDF page count is outside the supported 1–2000 page range.")
        except InvalidDocument:
            raise
        except Exception as exc:
            raise InvalidDocument("PDF is corrupted or cannot be safely read.") from exc
        mime="application/pdf"
    elif ext in SIGNATURES:
        if not head.startswith(SIGNATURES[ext]):
            raise InvalidDocument("File contents do not match the selected image/document format.")
        mime={".png":"image/png",".jpg":"image/jpeg",".jpeg":"image/jpeg",".doc":"application/msword"}[ext]
        pages=1 if ext in {".png",".jpg",".jpeg"} else None
    elif ext==".webp":
        if len(head)<12 or head[:4]!=b"RIFF" or head[8:12]!=b"WEBP":
            raise InvalidDocument("Invalid WebP image.")
        mime="image/webp";pages=1
    elif ext in {".docx",".pptx",".xlsx"}:
        if not zipfile.is_zipfile(path):
            raise InvalidDocument("Office document package is damaged or invalid.")
        expected={".docx":"word/document.xml",".pptx":"ppt/presentation.xml",".xlsx":"xl/workbook.xml"}[ext]
        try:
            with zipfile.ZipFile(path) as archive:
                names=set(archive.namelist())
                if expected not in names:
                    raise InvalidDocument("File contents do not match the selected Office format.")
                if len(names)>20000 or sum(x.file_size for x in archive.infolist())>200*1024*1024:
                    raise InvalidDocument("Office document expands beyond safety limits.")
        except InvalidDocument:
            raise
        except Exception as exc:
            raise InvalidDocument("Office document package is invalid.") from exc
        mime="application/vnd.openxmlformats-officedocument"
    elif ext==".txt":
        try:
            with path.open("r",encoding="utf-8-sig") as f:
                sample=f.read(65536)
            if "\x00" in sample:
                raise InvalidDocument("Text file contains binary data.")
        except UnicodeDecodeError as exc:
            raise InvalidDocument("Text file must use UTF-8 encoding.") from exc
        mime="text/plain"
    sha=hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda:f.read(1024*1024),b""):
            sha.update(block)
    return {"mime":mime,"page_count":pages,"sha256":sha.hexdigest(),"verified":True}


def selected_page_count(total: int, expression: str) -> int:
    expression=(expression or "").strip().lower()
    if not expression or expression=="all":
        return total
    if expression=="odd":
        return len(range(1,total+1,2))
    if expression=="even":
        return len(range(2,total+1,2))
    pages=set()
    try:
        for part in expression.split(","):
            part=part.strip()
            if "-" in part:
                start,end=(int(x.strip()) for x in part.split("-",1))
            else:
                start=end=int(part)
            if start<1 or end<start or end>total:
                raise ValueError
            pages.update(range(start,end+1))
    except (ValueError,TypeError):
        raise InvalidDocument("Page range is invalid for one or more selected documents.")
    return len(pages)

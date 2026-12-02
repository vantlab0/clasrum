"""Student-owned file uploads (MiniGPT attachments, course artwork, …).

Files are stored under ``media_root``; metadata in ``uploads``. Ownership is
enforced; no arbitrary path access. Size + type are validated. Nothing secret
is stored or logged.
"""
from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

from fastapi import APIRouter, UploadFile
from fastapi.responses import FileResponse

from app.config import get_settings
from app.core import errors
from app.core.deps import CurrentStudent, DbSession
from app.db.models import Upload

router = APIRouter(prefix="/uploads", tags=["uploads"])

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB
# Block executables / scripts; allow documents + images.
BLOCKED_SUFFIXES = {
    ".exe", ".dll", ".so", ".dylib", ".sh", ".bat", ".cmd", ".ps1",
    ".js", ".mjs", ".html", ".htm", ".svg",  # svg handled client-side; not served as html
    ".php", ".py", ".rb", ".jar", ".apk", ".msi", ".com",
}
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")

IMAGE_MIME_PREFIX = "image/"
DOCUMENT_MIMES = {
    "application/pdf", "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-powerpoint",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "text/plain", "text/csv", "text/markdown", "application/json", "application/rtf",
    "application/octet-stream",
}


def _media_root() -> Path:
    root = Path(get_settings().media_root or "data/uploads")
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_name(name: str) -> str:
    base = os.path.basename(name or "file")
    cleaned = _SAFE_NAME.sub("_", base).strip("._") or "file"
    return cleaned[:200]


def _kind(mime: str, name: str) -> str:
    if mime.startswith(IMAGE_MIME_PREFIX):
        return "image"
    if mime in DOCUMENT_MIMES or name.lower().endswith(
        (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".csv", ".md", ".rtf")
    ):
        return "document"
    return "file"


@router.post("", status_code=201)
async def upload_file(
    file: UploadFile, student: CurrentStudent, db: DbSession
) -> dict:
    original = file.filename or "file"
    suffix = os.path.splitext(original)[1].lower()
    if suffix in BLOCKED_SUFFIXES:
        raise errors.invalid_arguments(f"file type not allowed: {suffix}")

    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise errors.invalid_arguments(f"file exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit")
    if not data:
        raise errors.invalid_arguments("empty file")

    mime = (file.content_type or "application/octet-stream").split(";")[0].strip().lower()
    if mime in {"text/html", "image/svg+xml", "application/xhtml+xml"}:
        raise errors.invalid_arguments(f"file type not allowed: {mime}")

    safe = _safe_name(original)
    stored_name = f"{uuid.uuid4().hex}_{safe}"
    # Keep per-student subdirectory; never allow escaping the root.
    student_dir = _media_root() / student.id
    student_dir.mkdir(parents=True, exist_ok=True)
    dest = (student_dir / stored_name).resolve()
    if not str(dest).startswith(str(student_dir.resolve())):
        raise errors.invalid_arguments("invalid filename")
    with open(dest, "wb") as out:
        out.write(data)

    upload = Upload(
        student_id=student.id,
        filename=safe,
        mime_type=mime,
        size_bytes=len(data),
        storage_path=str(dest),
        kind=_kind(mime, safe),
    )
    db.add(upload)
    await db.flush()

    url = f"/api/v1/uploads/{upload.id}"
    return {
        "id": upload.id,
        "name": upload.filename,
        "mime_type": upload.mime_type,
        "size_bytes": upload.size_bytes,
        "kind": upload.kind,
        "url": url,
    }


@router.get("/{upload_id}")
async def download_upload(upload_id: str, student: CurrentStudent, db: DbSession):
    upload = await db.get(Upload, upload_id)
    if upload is None:
        raise errors.not_found("Upload not found")
    if upload.student_id != student.id:
        raise errors.forbidden("Upload belongs to another student")
    path = Path(upload.storage_path).resolve()
    # Never serve anything outside the media root.
    root = _media_root().resolve()
    if not str(path).startswith(str(root)) or not path.is_file():
        raise errors.not_found("Upload not found")
    return FileResponse(
        str(path), media_type=upload.mime_type, filename=upload.filename,
        content_disposition_type="attachment",
    )

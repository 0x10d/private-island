"""Local image attachments for user posts (no remote URLs, no SVG)."""
from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from pathlib import Path


MAX_IMAGE_BYTES = 8 * 1024 * 1024


class ImageError(ValueError):
    pass


@dataclass(slots=True)
class StoredImage:
    filename: str
    stored_name: str
    mime: str
    size: int
    sha256: str


def detect_image(data: bytes) -> tuple[str, str] | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", "gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    return None


def store_image(images_dir: Path, source_path: str | Path) -> StoredImage:
    path = Path(source_path).expanduser()
    if not path.exists():
        raise ImageError(f"找不到图片文件：{path}")
    if not path.is_file():
        raise ImageError(f"这不是一个文件：{path}")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ImageError(f"读取图片失败：{exc}") from exc
    if size <= 0:
        raise ImageError("图片文件是空的。")
    if size > MAX_IMAGE_BYTES:
        raise ImageError("图片太大了，单张最多 8MB。")
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ImageError(f"读取图片失败：{exc}") from exc
    detected = detect_image(data)
    if detected is None:
        raise ImageError("只支持 PNG、JPEG、GIF、WebP 图片。")
    mime, extension = detected
    digest = hashlib.sha256(data).hexdigest()
    stored_name = f"{digest[:24]}.{extension}"
    images_dir.mkdir(parents=True, exist_ok=True)
    target = images_dir / stored_name
    if not target.exists():
        target.write_bytes(data)
    return StoredImage(
        filename=path.name[:160],
        stored_name=stored_name,
        mime=mime,
        size=len(data),
        sha256=digest,
    )


def image_data_url(images_dir: Path, stored_name: str, mime: str) -> str:
    data = (images_dir / stored_name).read_bytes()
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{encoded}"


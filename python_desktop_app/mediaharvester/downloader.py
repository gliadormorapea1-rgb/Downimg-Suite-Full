from __future__ import annotations
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote
import hashlib, mimetypes, os, re, time
import requests
from PIL import Image, UnidentifiedImageError
from .scanner import UA, validate_public_url

class ImageQualityFilterError(ValueError):
    """An image was downloaded but did not meet the user's quality thresholds."""

def _check_image_quality(path: Path, min_width: int, min_height: int, min_file_size_bytes: int):
    size = path.stat().st_size
    if size < min_file_size_bytes:
        raise ImageQualityFilterError(f"الحجم {size} بايت أقل من الحد الأدنى {min_file_size_bytes} بايت")
    if min_width <= 0 and min_height <= 0:
        return
    # SVG is vector-based; pixel dimensions do not apply to it.
    with path.open("rb") as stream:
        head = stream.read(1024).lower()
    if b"<svg" in head:
        return
    try:
        with Image.open(path) as image:
            width, height = image.size
    except (UnidentifiedImageError, OSError) as exc:
        raise ImageQualityFilterError(f"تعذر التحقق من أبعاد الصورة: {exc}") from exc
    if width < min_width or height < min_height:
        raise ImageQualityFilterError(f"أبعاد الصورة {width}x{height} أقل من المطلوب {min_width}x{min_height}")

FOLDERS = {"image":"Images","pdf":"PDFs","video":"Videos"}

def safe_name(url, content_type=None):
    name = Path(unquote(urlparse(url).path)).name or "download"
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "download"
    if "." not in name and content_type:
        ext = mimetypes.guess_extension(content_type.split(";")[0].strip())
        if ext: name += ext
    return name[:180]

def file_hash(path):
    digest = hashlib.sha256(); size = 0
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b""):
            digest.update(chunk); size += len(chunk)
    return digest.hexdigest(), size

def download_file(url, kind, root: Path, timeout=60, max_bytes=8*1024**3, retries=3, progress=None, referer=None,
                  min_width=160, min_height=120, min_file_size_bytes=2048):
    if kind not in FOLDERS: raise ValueError("Unsupported media type")
    if not validate_public_url(url): raise ValueError("رفض رابط تنزيل غير عام أو غير صالح")
    folder = Path(root) / FOLDERS[kind]; folder.mkdir(parents=True, exist_ok=True)
    last_error = None
    for attempt in range(retries):
        try:
            target = folder / safe_name(url)
            temp = target.with_suffix(target.suffix + ".part")
            offset = temp.stat().st_size if temp.exists() else 0
            headers = {"User-Agent": UA}
            if referer:
                headers["Referer"] = referer
            if offset: headers["Range"] = f"bytes={offset}-"
            request_url = url
            response = None
            for _hop in range(6):
                if not validate_public_url(request_url):
                    raise ValueError("تم رفض تحويل التنزيل إلى عنوان غير عام")
                response = requests.get(
                    request_url, stream=True, timeout=(15, timeout),
                    headers=headers, allow_redirects=False,
                )
                if response.status_code not in (301, 302, 303, 307, 308):
                    break
                location = response.headers.get("Location")
                response.close()
                if not location:
                    raise ValueError("تحويل التنزيل لا يحتوي على عنوان وجهة")
                request_url = urljoin(request_url, location)
            else:
                raise ValueError("تجاوز التنزيل الحد المسموح من التحويلات")

            with response:
                if offset and response.status_code == 206:
                    mode = "ab"
                else:
                    offset = 0; response.raise_for_status(); mode = "wb"
                response.raise_for_status()
                length = response.headers.get("Content-Length")
                total = int(length) + offset if length and length.isdigit() else None
                if total and total > max_bytes: raise ValueError("الملف أكبر من الحد المسموح")
                downloaded = offset
                if progress: progress(downloaded, total)
                with temp.open(mode) as output:
                    for chunk in response.iter_content(512*1024):
                        if not chunk: continue
                        if output.tell() + len(chunk) > max_bytes: raise ValueError("الملف أكبر من الحد المسموح")
                        output.write(chunk); downloaded += len(chunk)
                        if progress: progress(downloaded, total)
                    output.flush(); os.fsync(output.fileno())
                if not temp.exists() or temp.stat().st_size == 0: raise IOError("استجابة فارغة")
                if kind == "image":
                    try:
                        _check_image_quality(temp, int(min_width), int(min_height), int(min_file_size_bytes))
                    except ImageQualityFilterError:
                        temp.unlink(missing_ok=True)
                        raise
                digest, size = file_hash(temp)
                final = folder / safe_name(url, response.headers.get("Content-Type"))
                if final.exists():
                    old_hash, _ = file_hash(final)
                    if old_hash == digest:
                        temp.unlink(missing_ok=True)
                        if progress: progress(size, size)
                        return final, digest, size
                    index = 1; stem, suffix = final.stem, final.suffix
                    while (folder / f"{stem}_{index}{suffix}").exists(): index += 1
                    final = folder / f"{stem}_{index}{suffix}"
                temp.replace(final)
                if progress: progress(size, size)
                return final, digest, size
        except ValueError:
            raise
        except Exception as exc:
            last_error = exc
            if attempt + 1 < retries: time.sleep(min(2**attempt, 8))
    raise RuntimeError(str(last_error))

def download_video_page(url, root: Path, progress=None):
    if not validate_public_url(url): raise ValueError("رابط فيديو غير صالح")
    try: import yt_dlp
    except ImportError as exc: raise RuntimeError("yt-dlp غير مثبت") from exc
    folder = Path(root) / "Videos"; folder.mkdir(parents=True, exist_ok=True)
    options = {
        "outtmpl": str(folder / "%(title).180B [%(id)s].%(ext)s"),
        "noplaylist": True, "continuedl": True, "retries": 3,
        "fragment_retries": 3, "overwrites": False, "quiet": True,
        "no_warnings": True,
        "progress_hooks": [lambda data: progress(data) if progress else None],
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=True)
        path = Path(ydl.prepare_filename(info))
        if not path.exists():
            matches = list(folder.glob(f"*[{info.get('id','')}]*"))
            path = matches[0] if matches else path
        if not path.exists(): raise RuntimeError("yt-dlp لم ينتج ملفًا")
        digest, size = file_hash(path)
        return path, digest, size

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

    # Accept SVG only when the document actually begins with an SVG root,
    # not merely because an HTML page embeds an inline <svg> element.
    with path.open("rb") as stream:
        head = stream.read(4096).lower()
    svg_head = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if svg_head.startswith(b"<?xml"):
        declaration_end = svg_head.find(b"?>")
        if declaration_end >= 0:
            svg_head = svg_head[declaration_end + 2:].lstrip()
    while svg_head.startswith(b"<!--"):
        comment_end = svg_head.find(b"-->")
        if comment_end < 0:
            break
        svg_head = svg_head[comment_end + 3:].lstrip()
    if svg_head.startswith((b"<svg", b"<!doctype svg")):
        return

    try:
        with Image.open(path) as image:
            width, height = image.size
            image.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise ImageQualityFilterError(f"تعذر التحقق من سلامة الصورة وأبعادها: {exc}") from exc
    if (min_width > 0 and width < min_width) or (min_height > 0 and height < min_height):
        raise ImageQualityFilterError(f"أبعاد الصورة {width}x{height} أقل من المطلوب {min_width}x{min_height}")


def _check_pdf_content(path: Path):
    with Path(path).open("rb") as stream:
        header = stream.read(1024)
    if b"%PDF-" not in header:
        raise ValueError("المحتوى الذي أعاده الخادم ليس ملف PDF صالحًا")


def _check_video_content(path: Path, content_type: str = ""):
    content_type = str(content_type or "").lower()
    with Path(path).open("rb") as stream:
        header = stream.read(2048).lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if "text/html" in content_type or "application/json" in content_type:
        raise ValueError("الخادم أعاد صفحة HTML أو JSON بدل ملف الفيديو")
    if header.startswith((b"<!doctype html", b"<html", b"<head", b"<body")):
        raise ValueError("الخادم أعاد صفحة ويب بدل ملف الفيديو")


def _check_audio_content(path: Path, content_type: str = ""):
    content_type = str(content_type or "").split(";", 1)[0].strip().lower()
    with Path(path).open("rb") as stream:
        header = stream.read(4096)
    lowered = header[:2048].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if content_type in {"text/html", "application/json", "text/plain"} or lowered.startswith(
        (b"<!doctype html", b"<html", b"<head", b"<body", b"{", b"[")
    ):
        raise ValueError("الخادم أعاد صفحة ويب أو بيانات نصية بدل ملف صوت")
    signatures = (
        b"ID3", b"OggS", b"fLaC", b"RIFF", b"FORM", b"MThd",
        b"\xff\xfb", b"\xff\xf3", b"\xff\xf2", b"\xff\xf1", b"\xff\xf9",
    )
    is_mp4 = len(header) >= 12 and header[4:8] == b"ftyp"
    if not (content_type.startswith("audio/") or any(header.startswith(x) for x in signatures) or is_mp4):
        raise ValueError("تعذر التحقق من أن المحتوى ملف صوتي صالح")

FOLDERS = {"image": "Images", "pdf": "PDFs", "video": "Videos", "audio": "Audio"}


def safe_name(url, content_type=None):
    name = Path(unquote(urlparse(url).path)).name or "download"
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "download"
    if "." not in name and content_type:
        ext = mimetypes.guess_extension(content_type.split(";")[0].strip())
        if ext:
            name += ext
    return name[:180]


def _partial_path(target: Path, url: str) -> Path:
    """Give each source URL its own resumable file, even when names collide."""
    key = hashlib.sha256(url.encode("utf-8")).hexdigest()[:20]
    return target.with_name(f".{target.name}.{key}.part")


def _parse_content_range(value: str | None):
    match = re.fullmatch(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", str(value or "").strip(), re.I)
    if not match:
        return None
    start, end = int(match.group(1)), int(match.group(2))
    total = None if match.group(3) == "*" else int(match.group(3))
    if end < start or (total is not None and (total <= end or total <= 0)):
        return None
    return start, end, total


def _get_response(url: str, headers: dict, timeout: int):
    """Follow redirects manually and revalidate every destination against SSRF rules."""
    request_url = url
    for _hop in range(6):
        if not validate_public_url(request_url):
            raise ValueError("تم رفض تحويل التنزيل إلى عنوان غير عام")
        response = requests.get(
            request_url, stream=True, timeout=(15, timeout),
            headers=headers, allow_redirects=False,
        )
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        location = response.headers.get("Location")
        response.close()
        if not location:
            raise ValueError("تحويل التنزيل لا يحتوي على عنوان وجهة")
        request_url = urljoin(request_url, location)
    raise ValueError("تجاوز التنزيل الحد المسموح من التحويلات")


def file_hash(path):
    digest = hashlib.sha256()
    size = 0
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _reserve_final_path(folder: Path, preferred: Path, digest: str):
    """Reserve a collision-free final filename before publishing a completed file.

    O_EXCL prevents simultaneous download workers from overwriting each other's
    output when different URLs share the same basename.
    """
    index = 0
    while True:
        candidate = preferred if index == 0 else folder / f"{preferred.stem}_{index}{preferred.suffix}"
        try:
            descriptor = os.open(str(candidate), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
        except FileExistsError:
            try:
                if candidate.is_file() and candidate.stat().st_size > 0:
                    existing_digest, _ = file_hash(candidate)
                    if existing_digest == digest:
                        return candidate, False
            except OSError:
                pass
            index += 1
            continue
        os.close(descriptor)
        return candidate, True


def download_file(url, kind, root: Path, timeout=60, max_bytes=8*1024**3, retries=3, progress=None, referer=None,
                  min_width=160, min_height=120, min_file_size_bytes=2048):
    if kind not in FOLDERS:
        raise ValueError("Unsupported media type")
    if not validate_public_url(url):
        raise ValueError("رفض رابط تنزيل غير عام أو غير صالح")
    folder = Path(root) / FOLDERS[kind]
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / safe_name(url)
    temp = _partial_path(target, url)
    last_error = None

    for attempt in range(retries):
        try:
            offset = temp.stat().st_size if temp.exists() else 0
            headers = {"User-Agent": UA}
            if referer:
                headers["Referer"] = referer
            if offset:
                headers["Range"] = f"bytes={offset}-"

            response = _get_response(url, headers, timeout)

            # A stale or malformed partial response must never be appended.
            if offset and response.status_code == 416:
                response.close()
                temp.unlink(missing_ok=True)
                offset = 0
                headers.pop("Range", None)
                response = _get_response(url, headers, timeout)
            elif offset and response.status_code == 206:
                content_range = _parse_content_range(response.headers.get("Content-Range"))
                if not content_range or content_range[0] != offset:
                    response.close()
                    temp.unlink(missing_ok=True)
                    offset = 0
                    headers.pop("Range", None)
                    response = _get_response(url, headers, timeout)

            with response:
                if response.status_code == 206:
                    content_range = _parse_content_range(response.headers.get("Content-Range"))
                    if not content_range or content_range[0] != offset:
                        raise ValueError("استجابة Range غير صالحة؛ لن يتم دمج أجزاء غير متطابقة")
                    _range_start, range_end, range_total = content_range
                    # A server may cap an open-ended Range response before EOF.
                    # Persist the returned segment, then request the next range on retry.
                    expected_segment_length = range_end - offset + 1
                    mode = "ab" if offset else "wb"
                    expected_total = range_total
                else:
                    response.raise_for_status()
                    # A 200 response ignores Range; restart rather than append.
                    offset = 0
                    mode = "wb"
                    expected_total = None

                length = response.headers.get("Content-Length")
                if response.status_code != 206:
                    expected_segment_length = int(length) if length and length.isdigit() else None
                elif length and length.isdigit() and int(length) != expected_segment_length:
                    raise IOError("حجم استجابة Range لا يطابق Content-Range")
                if expected_total is None and length and length.isdigit():
                    expected_total = int(length) + offset
                if expected_total is not None and expected_total > max_bytes:
                    raise ValueError("الملف أكبر من الحد المسموح")

                downloaded = offset
                received_this_response = 0
                if progress:
                    progress(downloaded, expected_total)
                with temp.open(mode) as output:
                    for chunk in response.iter_content(512 * 1024):
                        if not chunk:
                            continue
                        if downloaded + len(chunk) > max_bytes:
                            raise ValueError("الملف أكبر من الحد المسموح")
                        output.write(chunk)
                        downloaded += len(chunk)
                        received_this_response += len(chunk)
                        if progress:
                            progress(downloaded, expected_total)
                    output.flush()
                    os.fsync(output.fileno())

                if not temp.exists() or temp.stat().st_size == 0:
                    raise IOError("استجابة فارغة")
                if expected_segment_length is not None and received_this_response != expected_segment_length:
                    raise IOError(
                        f"جزء HTTP غير مكتمل: {received_this_response} من {expected_segment_length} بايت"
                    )
                if expected_total is not None and downloaded != expected_total:
                    raise IOError(f"التنزيل غير مكتمل: {downloaded} من {expected_total} بايت")

                if kind == "image":
                    try:
                        _check_image_quality(temp, int(min_width), int(min_height), int(min_file_size_bytes))
                    except ImageQualityFilterError:
                        temp.unlink(missing_ok=True)
                        raise
                elif kind == "pdf":
                    try:
                        _check_pdf_content(temp)
                    except ValueError:
                        temp.unlink(missing_ok=True)
                        raise
                elif kind == "video":
                    try:
                        _check_video_content(temp, response.headers.get("Content-Type", ""))
                    except ValueError:
                        temp.unlink(missing_ok=True)
                        raise
                elif kind == "audio":
                    try:
                        _check_audio_content(temp, response.headers.get("Content-Type", ""))
                    except ValueError:
                        temp.unlink(missing_ok=True)
                        raise

                digest, size = file_hash(temp)
                preferred = folder / safe_name(url, response.headers.get("Content-Type"))
                final, reserved = _reserve_final_path(folder, preferred, digest)
                if not reserved:
                    temp.unlink(missing_ok=True)
                    if progress:
                        progress(size, size)
                    return final, digest, size
                try:
                    # Windows antivirus/indexing software may briefly hold a
                    # newly-created destination. Retry the atomic publish rather
                    # than failing an otherwise complete download immediately.
                    for publish_attempt in range(8):
                        try:
                            os.replace(str(temp), str(final))
                            break
                        except PermissionError:
                            if publish_attempt == 7:
                                raise
                            time.sleep(0.05 * (publish_attempt + 1))
                except Exception:
                    final.unlink(missing_ok=True)
                    raise
                if progress:
                    progress(size, size)
                return final, digest, size

        except ValueError:
            raise
        except Exception as exc:
            last_error = exc
            if attempt + 1 < retries:
                time.sleep(min(2 ** attempt, 8))
    raise RuntimeError(str(last_error))


def _video_request_headers(referer=None):
    """Build yt-dlp request headers without forwarding an unsafe referrer."""
    headers = {"User-Agent": UA}
    if referer and validate_public_url(referer):
        headers["Referer"] = referer
    return headers



def download_audio_page(url, root: Path, progress=None, referer=None):
    """Download an audio-only page or manifest through yt-dlp without video merging."""
    if not validate_public_url(url):
        raise ValueError("رابط صوت غير صالح")
    try:
        import yt_dlp
    except ImportError as exc:
        raise RuntimeError("yt-dlp غير مثبت") from exc
    folder = Path(root) / "Audio"
    folder.mkdir(parents=True, exist_ok=True)
    options = {
        "outtmpl": str(folder / "%(title).180B [%(id)s].%(ext)s"),
        "format": "bestaudio/best",
        "noplaylist": True, "continuedl": True, "retries": 5,
        "fragment_retries": 10, "overwrites": False, "quiet": True,
        "no_warnings": True, "keepvideo": False,
        "progress_hooks": [lambda data: progress(data) if progress else None],
        "http_headers": _video_request_headers(referer),
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=True)
        prepared = Path(ydl.prepare_filename(info))
        audio_id = str(info.get("id", ""))
        matches = sorted(
            (p for p in folder.iterdir()
             if p.is_file() and f"[{audio_id}]" in p.name
             and not p.name.endswith((".part", ".ytdl"))),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        ) if audio_id else []
        audio_suffixes = {".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".flac", ".webm", ".mka"}
        path = next((p for p in matches if p.suffix.lower() in audio_suffixes), None)
        if path is None and prepared.exists():
            path = prepared
        if path is None or not path.exists():
            raise RuntimeError("yt-dlp لم ينتج ملف صوت مكتملًا")
        digest, size = file_hash(path)
        return path, digest, size


def download_video_page(url, root: Path, progress=None, referer=None):
    if not validate_public_url(url):
        raise ValueError("رابط فيديو غير صالح")
    try:
        import yt_dlp
    except ImportError as exc:
        raise RuntimeError("yt-dlp غير مثبت") from exc
    folder = Path(root) / "Videos"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        import imageio_ffmpeg
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        raise RuntimeError("مكوّن FFmpeg غير متاح؛ أعد تثبيت نسخة Downimg Suite الكاملة.") from exc

    options = {
        "outtmpl": str(folder / "%(title).180B [%(id)s].%(ext)s"),
        "format": "bestvideo+bestaudio/best",
        "prefer_ffmpeg": True,
        "merge_output_format": "mkv",
        "ffmpeg_location": ffmpeg_exe,
        "noplaylist": True, "continuedl": True, "retries": 5,
        "fragment_retries": 10, "overwrites": False, "quiet": True,
        "no_warnings": True, "keepvideo": False,
        "progress_hooks": [lambda data: progress(data) if progress else None],
        "http_headers": _video_request_headers(referer),
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=True)
        prepared = Path(ydl.prepare_filename(info))
        video_id = str(info.get("id", ""))
        matches = sorted(
            (p for p in folder.iterdir()
             if p.is_file() and f"[{video_id}]" in p.name
             and not p.name.endswith((".part", ".ytdl"))),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        ) if video_id else []
        path = next((p for p in matches if p.suffix.lower() in {".mkv", ".mp4", ".webm", ".mov"}), None)
        if path is None and prepared.exists():
            path = prepared
        if path is None or not path.exists():
            raise RuntimeError("yt-dlp لم ينتج ملف فيديو مكتملًا بعد دمج الصوت والصورة")
        digest, size = file_hash(path)
        return path, digest, size

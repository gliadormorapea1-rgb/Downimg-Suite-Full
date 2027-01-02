from pathlib import Path
import pytest
from threading import Event, Barrier
from concurrent.futures import ThreadPoolExecutor
from mediaharvester.db import Store
from mediaharvester.scanner import classify_url, is_video_page, is_stream_manifest, _extract
from mediaharvester.gui import parse_input_urls
from mediaharvester import worker as worker_module
from mediaharvester.worker import CrawlWorker

def test_media_url_classification():
    assert classify_url("https://example.test/a.jpg") == "image"
    assert classify_url("https://example.test/manual.pdf?download=1") == "pdf"
    assert classify_url("https://example.test/movie.mp4") == "video"
    assert classify_url("https://example.test/page") is None


def test_audio_url_classification_and_network_mime_detection():
    from mediaharvester.scanner import _kind_from_network_response

    assert classify_url("https://cdn.example.test/audio/track.mp3?token=abc") == "audio"
    assert classify_url("https://cdn.example.test/audio/track.flac") == "audio"
    assert classify_url("https://cdn.example.test/audio/track.mp4") == "video"
    assert _kind_from_network_response(
        "https://cdn.example.test/stream?id=audio",
        {"content-type": "audio/mpeg"},
    ) == "audio"
    assert _kind_from_network_response(
        "https://cdn.example.test/stream?id=audio",
        {"content-type": "audio/ogg; codecs=opus"},
    ) == "audio"
    assert _kind_from_network_response(
        "https://cdn.example.test/live/playlist",
        {"content-type": "audio/mpegurl"},
    ) == "audio"
    assert _kind_from_network_response(
        "https://cdn.example.test/live/audio.m3u8",
        {"content-type": "audio/x-mpegurl"},
    ) == "audio"
    assert _kind_from_network_response(
        "https://cdn.example.test/live/playlist",
        {"content-type": "application/vnd.apple.mpegurl"},
    ) == "video"
    # Fragmented audio is not a standalone downloadable track.
    assert _kind_from_network_response(
        "https://cdn.example.test/chunk",
        {"content-type": "audio/mp4"},
    ) is None
    assert _kind_from_network_response(
        "https://cdn.example.test/download?id=track",
        {
            "content-type": "audio/mp4",
            "content-disposition": 'attachment; filename="recording.m4a"',
        },
    ) == "audio"


def test_audio_content_validation_accepts_audio_and_rejects_html(tmp_path: Path):
    from mediaharvester.downloader import _check_audio_content

    audio = tmp_path / "track.mp3"
    audio.write_bytes(b"ID3" + b"\\x00" * 24)
    _check_audio_content(audio, "audio/mpeg")

    html = tmp_path / "fake.mp3"
    html.write_text("<html><body>login required</body></html>", encoding="utf-8")
    with pytest.raises(ValueError, match="صفحة ويب"):
        _check_audio_content(html, "text/html")


def test_audio_downloads_have_a_dedicated_output_folder():
    from mediaharvester.downloader import FOLDERS

    assert FOLDERS["audio"] == "Audio"


def test_browser_media_scripts_include_audio_elements():
    from mediaharvester.scanner import _frame_media_script

    assert "audio,video,source" in _frame_media_script()


def test_audio_only_manifest_is_recognized_for_stream_download():
    assert is_stream_manifest(
        "https://cdn.example.test/live/playlist",
        "audio/mpegurl",
    )
    assert is_stream_manifest(
        "https://cdn.example.test/live/playlist",
        "audio/x-mpegurl",
    )


def test_video_page_host_detection():
    assert is_video_page("https://www.youtube.com/watch?v=abc")
    assert is_video_page("https://vimeo.com/123")
    assert not is_video_page("https://example.test/video")


def test_play_control_script_uses_only_exact_labels_and_respects_limit():
    from mediaharvester.scanner import PLAY_CONTROL_LABELS, _play_control_script

    assert PLAY_CONTROL_LABELS == {
        "play", "play video", "watch video", "تشغيل", "تشغيل الفيديو"
    }
    script = _play_control_script(2)
    assert "slice(0,2)" in script
    assert "labels.some(x=>allowed.has(x))" in script
    assert "download" not in script.lower()
    assert "accept" not in script.lower()


def test_network_response_media_detection_without_file_extension():
    from mediaharvester.scanner import _kind_from_network_response

    assert _kind_from_network_response(
        "https://cdn.example.test/stream?id=123",
        {"content-type": "video/mp4"},
    ) == "video"
    assert _kind_from_network_response(
        "https://cdn.example.test/master?token=x",
        {"content-type": "application/vnd.apple.mpegurl"},
    ) == "video"
    assert _kind_from_network_response(
        "https://cdn.example.test/manifest",
        {"content-type": "application/dash+xml"},
    ) == "video"
    assert _kind_from_network_response(
        "https://cdn.example.test/chunk",
        {"content-type": "video/mp2t"},
    ) is None


def test_manifest_urls_are_recognized_as_video_sources():
    assert is_video_page("https://cdn.example.test/live/master.m3u8?token=abc")
    assert is_video_page("https://cdn.example.test/live/manifest.mpd")

def test_extensionless_stream_manifests_are_detected_from_mime_type():
    from mediaharvester.scanner import is_stream_manifest

    assert is_stream_manifest(
        "https://cdn.example.test/manifest?token=secret",
        "application/vnd.apple.mpegurl",
    )
    assert is_stream_manifest(
        "https://cdn.example.test/live?id=42",
        "application/dash+xml; charset=utf-8",
    )
    assert not is_stream_manifest(
        "https://cdn.example.test/video?id=42",
        "video/mp4",
    )

def test_browser_network_discoveries_are_deduplicated_and_bounded():
    from mediaharvester.scanner import _remember_network_media

    queue = []
    seen = set()
    assert _remember_network_media(
        queue, seen, "https://cdn.example.test/a", "video", "video/mp4", limit=2
    )
    assert not _remember_network_media(
        queue, seen, "https://cdn.example.test/a", "video", "video/mp4", limit=2
    )
    assert _remember_network_media(
        queue, seen, "https://cdn.example.test/b", "image", "image/jpeg", limit=2
    )
    assert not _remember_network_media(
        queue, seen, "https://cdn.example.test/c", "video", "video/mp4", limit=2
    )
    assert len(queue) == 2
    assert queue[0][1] == "video"

def test_extract_lazy_srcset_css_and_links():
    html = """<html><head><style>.hero{background:url('/img/bg.png')}</style></head>
    <body><img data-src='/img/a.jpg' srcset='/img/s.jpg 300w, /img/l.jpg 1200w'>
    <a href='/gallery'>Gallery</a><div style=\"background-image:url('/img/card.webp')\"></div></body></html>"""
    media, links = _extract(html, "https://example.test/start")
    assert "https://example.test/img/l.jpg" in media
    assert "https://example.test/img/bg.png" in media
    assert "https://example.test/img/card.webp" in media
    assert "https://example.test/gallery" in links

def test_persistent_queue_retries_and_completes(tmp_path: Path):
    store = Store(tmp_path / "queue.sqlite3")
    store.add_many([{"url":"https://example.test/file.pdf","kind":"pdf"}])
    job = store.next_job()
    assert job and job["attempts"] == 1
    store.fail(job["id"], "network failure")
    retry = store.next_job()
    assert retry and retry["attempts"] == 2
    store.finish(retry["id"], tmp_path / "file.pdf", "abc123", 42)
    assert store.counts()["done"] == 1

def test_pdf_selection_queue_only_downloads_selected_urls(tmp_path: Path):
    store = Store(tmp_path / "queue.sqlite3")
    pdf_a = {"url":"https://example.test/docs/a.pdf","kind":"pdf","page":"https://example.test/docs"}
    pdf_b = {"url":"https://example.test/docs/b.pdf","kind":"pdf","page":"https://example.test/docs"}
    image = {"url":"https://example.test/img/a.jpg","kind":"image","page":"https://example.test"}
    store.add_many([image])
    store.enqueue_selected([pdf_a, pdf_b])
    selected = store.next_job([pdf_b["url"]])
    assert selected and selected["url"] == pdf_b["url"]
    assert store.next_job([pdf_b["url"]]) is None
    assert store.next_job([image["url"]]) is not None

def test_selected_pdf_keeps_completed_file_from_duplicate_redownload(tmp_path: Path):
    store = Store(tmp_path / "queue.sqlite3")
    item = {"url":"https://example.test/docs/a.pdf","kind":"pdf"}
    store.enqueue_selected([item])
    job = store.next_job([item["url"]])
    store.finish(job["id"], tmp_path / "a.pdf", "hash", 10)
    store.enqueue_selected([item])
    assert store.next_job([item["url"]]) is None

def test_markdown_url_with_escaped_hostname_punctuation():
    urls, invalid = parse_input_urls(
        r"[Manual](https://www\\.scribd.com/document/669214155/Manual-of-Poultry-Diseases)"
    )
    assert not invalid
    assert urls == ["https://www.scribd.com/document/669214155/Manual-of-Poultry-Diseases"]

def test_markdown_link_uses_destination_not_link_label():
    urls, invalid = parse_input_urls(
        "[AAAP Manual | PDF](https://www.scribd.com/document/661001083/AAAP-Manual)"
    )
    assert not invalid
    assert urls == ["https://www.scribd.com/document/661001083/AAAP-Manual"]

def test_srcset_prefers_largest_image_variant():
    html = """<img src="/thumb/photo-320.jpg"
        srcset="/thumb/photo-320.jpg 320w, /large/photo-1600.jpg 1600w">"""
    media, _ = _extract(html, "https://example.test/gallery")
    assert media == ["https://example.test/large/photo-1600.jpg"]

def test_explicit_original_image_beats_thumbnail_srcset():
    html = """<img src="/thumb/photo-320.jpg"
        data-original="/full/photo.jpg"
        srcset="/thumb/photo-320.jpg 320w, /large/photo-1600.jpg 1600w">"""
    media, _ = _extract(html, "https://example.test/gallery")
    assert media == ["https://example.test/full/photo.jpg"]

def test_data_src_is_used_when_no_original_or_srcset_exists():
    html = """<img data-src="/lazy/photo.jpg">"""
    media, _ = _extract(html, "https://example.test/gallery")
    assert media == ["https://example.test/lazy/photo.jpg"]

def test_images_start_downloading_before_scan_finishes(monkeypatch, tmp_path: Path):
    downloaded = Event()
    item = {
        "url": "https://example.test/images/original.jpg",
        "kind": "image",
        "page": "https://example.test/gallery",
    }

    def fake_download(url, kind, root, progress=None, referer=None, **_quality_options):
        assert referer == item["page"]
        downloaded.set()
        return root / "Images" / "original.jpg", "sha256", 123

    def fake_scan(url, kinds, max_pages, depth, sitemap, progress=None,
                  render_js=True, scroll_steps=8, on_discovered=None, should_stop=None):
        assert callable(should_stop)
        on_discovered(item)
        assert downloaded.wait(3), "download did not begin while scanning"
        return [item]

    monkeypatch.setattr(worker_module, "download_file", fake_download)
    monkeypatch.setattr(worker_module, "scan_site", fake_scan)
    monkeypatch.setattr(worker_module, "register_image", lambda *args, **kwargs: None)

    worker = CrawlWorker(["https://example.test/gallery"], {"image"}, tmp_path)
    worker.run()
    assert downloaded.is_set()
    assert worker.store.counts().get("done") == 1



def test_video_request_headers_include_only_valid_source_referer(monkeypatch):
    from mediaharvester import downloader as downloader_module

    monkeypatch.setattr(
        downloader_module, "validate_public_url",
        lambda url: url == "https://example.test/watch"
    )
    headers = downloader_module._video_request_headers("https://example.test/watch")
    assert headers["Referer"] == "https://example.test/watch"
    assert headers["User-Agent"] == downloader_module.UA

    unsafe = downloader_module._video_request_headers("http://127.0.0.1/private")
    assert "Referer" not in unsafe
    assert unsafe["User-Agent"] == downloader_module.UA


def test_mediaharvester_blocks_private_redirect_before_following(monkeypatch, tmp_path: Path):
    from mediaharvester import downloader as downloader_module

    calls = []

    class FakeResponse:
        status_code = 302
        headers = {"Location": "http://169.254.169.254/latest/meta-data"}

        def close(self):
            pass

    def fake_get(url, **_kwargs):
        calls.append(url)
        return FakeResponse()

    def fake_validate(url):
        if "169.254.169.254" in url:
            return False
        return True

    monkeypatch.setattr(downloader_module.requests, "get", fake_get)
    monkeypatch.setattr(downloader_module, "validate_public_url", fake_validate)

    with pytest.raises(ValueError, match="تحويل التنزيل"):
        downloader_module.download_file(
            "https://example.org/file.pdf", "pdf", tmp_path, retries=1
        )

    assert calls == ["https://example.org/file.pdf"]


def test_mediaharvester_scanner_blocks_private_redirects(monkeypatch):
    from mediaharvester import scanner as scanner_module

    calls = []

    class FakeResponse:
        status_code = 302
        headers = {"Location": "http://127.0.0.1:8000/internal"}

        def close(self):
            pass

    class FakeSession:
        def get(self, url, **_kwargs):
            calls.append(url)
            return FakeResponse()

    def fake_validate(url):
        return "127.0.0.1" not in url

    monkeypatch.setattr(scanner_module, "validate_public_url", fake_validate)

    with pytest.raises(ValueError, match="عنوان غير عام"):
        scanner_module._safe_get(
            FakeSession(), "https://example.org/page", timeout=2
        )

    assert calls == ["https://example.org/page"]


def test_partial_download_paths_are_isolated_by_full_source_url(tmp_path: Path):
    from mediaharvester.downloader import _partial_path, safe_name

    first = "https://cdn.example.test/files/photo.jpg?token=first"
    second = "https://cdn.example.test/other/photo.jpg?token=second"
    target = tmp_path / safe_name(first)
    assert safe_name(first) == safe_name(second)
    assert _partial_path(target, first) != _partial_path(target, second)


def test_resumable_download_appends_only_matching_content_range(monkeypatch, tmp_path: Path):
    from mediaharvester import downloader as downloader_module

    url = "https://cdn.example.test/files/archive.bin"
    target = tmp_path / "PDFs" / "archive.bin"
    partial = downloader_module._partial_path(target, url)
    partial.parent.mkdir(parents=True)
    partial.write_bytes(b"%PD")
    calls = []

    class FakeResponse:
        status_code = 206
        headers = {"Content-Range": "bytes 3-7/8", "Content-Length": "5",
                   "Content-Type": "application/octet-stream"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def close(self):
            pass

        def raise_for_status(self):
            pass

        def iter_content(self, _chunk_size):
            yield b"F-abc"

    def fake_get(request_url, **kwargs):
        calls.append((request_url, dict(kwargs["headers"])))
        return FakeResponse()

    monkeypatch.setattr(downloader_module, "validate_public_url", lambda _url: True)
    monkeypatch.setattr(downloader_module.requests, "get", fake_get)
    path, _digest, size = downloader_module.download_file(
        url, "pdf", tmp_path, retries=1
    )

    assert calls[0][1]["Range"] == "bytes=3-"
    assert path.read_bytes() == b"%PDF-abc"
    assert size == 8


def test_mismatched_content_range_discards_partial_and_restarts(monkeypatch, tmp_path: Path):
    from mediaharvester import downloader as downloader_module

    url = "https://cdn.example.test/files/archive.bin"
    target = tmp_path / "PDFs" / "archive.bin"
    partial = downloader_module._partial_path(target, url)
    partial.parent.mkdir(parents=True)
    partial.write_bytes(b"%PD")
    calls = []

    class FakeResponse:
        def __init__(self, status, headers, body):
            self.status_code = status
            self.headers = headers
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def close(self):
            pass

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def iter_content(self, _chunk_size):
            yield self.body

    def fake_get(request_url, **kwargs):
        calls.append(dict(kwargs["headers"]))
        if len(calls) == 1:
            return FakeResponse(
                206, {"Content-Range": "bytes 2-7/8", "Content-Length": "6"}, b"DF-abc"
            )
        return FakeResponse(
            200, {"Content-Length": "8", "Content-Type": "application/octet-stream"}, b"%PDF-abc"
        )

    monkeypatch.setattr(downloader_module, "validate_public_url", lambda _url: True)
    monkeypatch.setattr(downloader_module.requests, "get", fake_get)
    path, _digest, size = downloader_module.download_file(
        url, "pdf", tmp_path, retries=1
    )

    assert calls[0]["Range"] == "bytes=3-"
    assert "Range" not in calls[1]
    assert path.read_bytes() == b"%PDF-abc"
    assert size == 8


def test_content_range_parser_rejects_malformed_and_accepts_valid_values():
    from mediaharvester.downloader import _parse_content_range

    assert _parse_content_range("bytes 10-19/20") == (10, 19, 20)
    assert _parse_content_range("bytes 10-19/*") == (10, 19, None)
    assert _parse_content_range("bytes 9-19/20") == (9, 19, 20)
    assert _parse_content_range("bytes 10-20/20") is None
    assert _parse_content_range("not-a-range") is None


def test_rescan_requeues_failed_and_skipped_jobs_but_preserves_completed_jobs(tmp_path: Path):
    store = Store(tmp_path / "queue.sqlite3")
    failed = {"url": "https://example.test/files/failed.pdf", "kind": "pdf", "page": "https://example.test"}
    skipped = {"url": "https://example.test/images/small.jpg", "kind": "image", "page": "https://example.test"}
    done = {"url": "https://example.test/files/done.pdf", "kind": "pdf", "page": "https://example.test"}
    store.add_many([failed, skipped, done])

    failed_job = store.next_job([failed["url"]])
    store.fail(failed_job["id"], "temporary error")
    skipped_job = store.next_job([skipped["url"]])
    store.skip(skipped_job["id"], "below quality threshold")
    done_job = store.next_job([done["url"]])
    store.finish(done_job["id"], tmp_path / "done.pdf", "sha256", 123)

    store.add_many([failed, skipped, done])

    statuses = store.statuses_for_urls([failed["url"], skipped["url"], done["url"]])
    assert statuses[failed["url"]]["status"] == "queued"
    assert statuses[skipped["url"]]["status"] == "queued"
    assert statuses[done["url"]]["status"] == "done"

    retry = store.next_job([failed["url"]])
    assert retry and retry["attempts"] == 1


def test_next_job_claim_is_exclusive_between_concurrent_store_instances(tmp_path: Path):
    path = tmp_path / "queue.sqlite3"
    Store(path).add_many([
        {"url": "https://example.test/one.pdf", "kind": "pdf"},
        {"url": "https://example.test/two.pdf", "kind": "pdf"},
    ])
    barrier = Barrier(3)

    def claim():
        local_store = Store(path)
        barrier.wait()
        return local_store.next_job()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(claim)
        second = pool.submit(claim)
        barrier.wait()
        claimed = [first.result(), second.result()]

    assert all(job is not None for job in claimed)
    assert len({job["id"] for job in claimed}) == 2
    assert {job["status"] for job in claimed} == {"downloading"}


def test_download_resumes_when_server_caps_open_ended_range_response(monkeypatch, tmp_path: Path):
    from mediaharvester import downloader as downloader_module

    url = "https://cdn.example.test/files/archive.bin"
    target = tmp_path / "PDFs" / "archive.bin"
    partial = downloader_module._partial_path(target, url)
    partial.parent.mkdir(parents=True)
    partial.write_bytes(b"%PD")
    calls = []

    class FakeResponse:
        def __init__(self, content_range, body):
            self.status_code = 206
            self.headers = {
                "Content-Range": content_range,
                "Content-Length": str(len(body)),
                "Content-Type": "application/octet-stream",
            }
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def close(self):
            pass

        def raise_for_status(self):
            pass

        def iter_content(self, _chunk_size):
            yield self.body

    def fake_get(_url, **kwargs):
        calls.append(kwargs["headers"].get("Range"))
        if len(calls) == 1:
            return FakeResponse("bytes 3-5/8", b"F-a")
        return FakeResponse("bytes 6-7/8", b"bc")

    monkeypatch.setattr(downloader_module, "validate_public_url", lambda _url: True)
    monkeypatch.setattr(downloader_module.requests, "get", fake_get)
    path, _digest, size = downloader_module.download_file(
        url, "pdf", tmp_path, retries=2
    )

    assert calls == ["bytes=3-", "bytes=6-"]
    assert path.read_bytes() == b"%PDF-abc"
    assert size == 8


def test_selected_pdf_downloads_run_in_parallel(monkeypatch, tmp_path: Path):
    barrier = Barrier(2)
    started = []
    items = [
        {"url": "https://example.test/docs/one.pdf", "kind": "pdf", "page": "https://example.test"},
        {"url": "https://example.test/docs/two.pdf", "kind": "pdf", "page": "https://example.test"},
    ]

    def fake_download(url, kind, root, **_kwargs):
        started.append(url)
        barrier.wait(timeout=4)
        path = root / "PDFs" / Path(url).name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(url.encode("utf-8"))
        return path, "sha256-" + Path(url).stem, path.stat().st_size

    monkeypatch.setattr(worker_module, "download_file", fake_download)
    worker = CrawlWorker([], {"pdf"}, tmp_path, selected_items=items, download_workers=2)
    worker.run()

    assert len(started) == 2
    assert worker.store.counts().get("done") == 2


def test_parallel_final_filename_reservations_do_not_overwrite(tmp_path: Path):
    from mediaharvester.downloader import _reserve_final_path, file_hash

    folder = tmp_path / "Images"
    folder.mkdir()
    preferred = folder / "same-name.jpg"
    barrier = Barrier(3)

    def publish(payload):
        temp = folder / (payload.decode("ascii") + ".part")
        temp.write_bytes(payload)
        digest, _size = file_hash(temp)
        barrier.wait()
        final, reserved = _reserve_final_path(folder, preferred, digest)
        if reserved:
            temp.replace(final)
        else:
            temp.unlink()
        return final

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(publish, b"first")
        second = pool.submit(publish, b"second")
        barrier.wait()
        paths = [first.result(), second.result()]

    assert len(set(paths)) == 2
    assert {path.read_bytes() for path in paths} == {b"first", b"second"}


def test_selected_queue_supports_more_than_999_urls(tmp_path: Path):
    store = Store(tmp_path / "queue.sqlite3")
    urls = [f"https://example.test/docs/{index}.pdf" for index in range(1001)]
    store.add_many([{"url": url, "kind": "pdf"} for url in urls])
    with store.connect() as db:
        db.execute("UPDATE jobs SET status='done' WHERE id <= 1000")

    job = store.next_job(urls)
    assert job is not None
    assert job["url"] == urls[-1]


def test_completed_files_are_deduplicated_by_kind_and_sha256(tmp_path: Path):
    from mediaharvester.downloader import file_hash

    store = Store(tmp_path / "queue.sqlite3")
    first = {"url": "https://example.test/images/first.jpg", "kind": "image"}
    second = {"url": "https://cdn.example.net/assets/copy.jpg", "kind": "image"}
    store.add_many([first, second])

    images = tmp_path / "Images"
    images.mkdir()
    first_path = images / "first.jpg"
    second_path = images / "copy.jpg"
    first_path.write_bytes(b"same image bytes")
    second_path.write_bytes(b"same image bytes")
    digest, size = file_hash(first_path)

    first_job = store.next_job([first["url"]])
    assert first_job is not None
    assert store.finish_deduplicated(first_job["id"], first_path, digest, size) == first_path

    second_job = store.next_job([second["url"]])
    assert second_job is not None
    reused = store.finish_deduplicated(second_job["id"], second_path, digest, size)

    assert reused == first_path
    rows = store.statuses_for_urls([first["url"], second["url"]])
    assert rows[first["url"]]["status"] == "done"
    assert rows[second["url"]]["status"] == "done"
    assert store.rows()[0]["output"] == str(first_path)



def test_hls_encryption_markers_are_detected_without_exposing_key_uri():
    from mediaharvester.scanner import detect_stream_protection

    result = detect_stream_protection(
        '#EXTM3U\\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI="https://keys.example.test/secret"\\n',
        "application/vnd.apple.mpegurl",
    )
    assert result == {"protected": True, "format": "hls", "reason": "sample_aes"}
    assert "secret" not in str(result)


def test_hls_aes128_is_reported_as_encrypted():
    from mediaharvester.scanner import detect_stream_protection

    result = detect_stream_protection(
        '#EXTM3U\\n#EXT-X-KEY:METHOD=AES-128,URI="https://keys.example.test/key"\\n'
    )
    assert result == {"protected": True, "format": "hls", "reason": "aes_128"}


def test_dash_content_protection_is_detected_without_reading_license_data():
    from mediaharvester.scanner import detect_stream_protection

    result = detect_stream_protection(
        '<MPD><Period><AdaptationSet><ContentProtection schemeIdUri="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"/></AdaptationSet></Period></MPD>',
        "application/dash+xml",
    )
    assert result == {"protected": True, "format": "dash", "reason": "content_protection"}


def test_clear_hls_and_dash_are_not_marked_as_protected():
    from mediaharvester.scanner import detect_stream_protection

    assert detect_stream_protection("#EXTM3U\\n#EXTINF:5,\\nsegment.ts")["protected"] is False
    assert detect_stream_protection("<MPD><Period/></MPD>", "application/dash+xml")["protected"] is False


def test_hls_key_method_none_is_not_marked_as_encrypted():
    from mediaharvester.scanner import detect_stream_protection

    result = detect_stream_protection('#EXTM3U\\n#EXT-X-KEY:METHOD=NONE\\n')
    assert result["protected"] is False

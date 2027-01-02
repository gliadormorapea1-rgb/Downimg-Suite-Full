from pathlib import Path

import pytest
from PIL import Image

from mediaharvester.downloader import ImageQualityFilterError, _check_image_quality


def test_mediaharvester_accepts_image_that_meets_quality_thresholds(tmp_path: Path):
    image_path = tmp_path / "large.jpg"
    Image.new("RGB", (640, 480), "white").save(image_path, format="JPEG")
    _check_image_quality(image_path, min_width=320, min_height=240, min_file_size_bytes=100)


def test_mediaharvester_rejects_image_below_minimum_dimensions(tmp_path: Path):
    image_path = tmp_path / "small.png"
    Image.new("RGB", (80, 60), "white").save(image_path, format="PNG")
    with pytest.raises(ImageQualityFilterError, match="أبعاد الصورة"):
        _check_image_quality(image_path, min_width=160, min_height=120, min_file_size_bytes=0)


def test_mediaharvester_rejects_image_below_minimum_file_size(tmp_path: Path):
    image_path = tmp_path / "tiny.png"
    Image.new("RGB", (640, 480), "white").save(image_path, format="PNG")
    with pytest.raises(ImageQualityFilterError, match="أقل من الحد الأدنى"):
        _check_image_quality(image_path, min_width=0, min_height=0, min_file_size_bytes=10_000_000)


def test_mediaharvester_does_not_fetch_or_apply_robots_txt(monkeypatch):
    from mediaharvester import scanner

    calls = []

    class FakeResponse:
        url = "https://example.org/"
        headers = {"Content-Type": "text/html; charset=utf-8"}
        text = "<html><body><a href='/private/page'>private</a></body></html>"

    monkeypatch.setattr(scanner, "validate_public_url", lambda _url: True)

    def fake_get(_session, url, **_kwargs):
        calls.append(url)
        return FakeResponse()

    monkeypatch.setattr(scanner, "_safe_get", fake_get)
    scanner.scan_site(
        "https://example.org/", set(), max_pages=2, max_depth=1,
        include_sitemap=False, render_js=False,
    )

    assert calls == ["https://example.org/", "https://example.org/private/page"]


def test_mediaharvester_disables_image_quality_filters_when_all_limits_are_zero(tmp_path: Path):
    image_path = tmp_path / "tiny.png"
    Image.new("RGB", (8, 8), "white").save(image_path, format="PNG")
    _check_image_quality(image_path, min_width=0, min_height=0, min_file_size_bytes=0)


def test_mediaharvester_prefers_largest_picture_source():
    from mediaharvester.scanner import _extract

    html = """
    <html><body>
      <picture>
        <source srcset="/images/small.webp 640w, /images/original.webp 2400w">
        <img src="/thumb.jpg" srcset="/thumb-320.jpg 320w" alt="Photo">
      </picture>
    </body></html>
    """
    media, _links = _extract(html, "https://example.org/gallery")
    assert "https://example.org/images/original.webp" in media


def test_scanner_extracts_external_download_links_forms_and_meta_refresh():
    from mediaharvester.scanner import _extract, is_download_candidate

    html = '''
    <html><head>
      <meta http-equiv="refresh" content="0; url=https://cdn.example.net/files/report.pdf">
    </head><body>
      <a href="https://downloads.example.net/get?id=42">Download file</a>
      <a href="https://other.example.net/about">Ordinary page</a>
      <form action="https://files.example.org/download"><button>Save</button></form>
    </body></html>
    '''
    _media, links = _extract(html, "https://example.org/start")
    assert "https://cdn.example.net/files/report.pdf" in links
    assert "https://downloads.example.net/get?id=42" in links
    assert "https://files.example.org/download" in links
    assert is_download_candidate("https://other.example.net/about") is False
    assert is_download_candidate("https://downloads.example.net/get?id=42") is True


def test_scanner_follows_external_download_link_and_detects_pdf_by_content_type(monkeypatch):
    from mediaharvester import scanner

    calls = []

    class FakeResponse:
        def __init__(self, url, headers, body):
            self.url = url
            self.headers = headers
            self.text = body

    def fake_get(_session, url, **_kwargs):
        calls.append(url)
        if url == "https://example.org/start":
            return FakeResponse(
                url, {"Content-Type": "text/html"},
                '<a href="https://downloads.example.net/get?id=42">Download</a>'
            )
        return FakeResponse(
            "https://cdn.example.net/resource?id=42",
            {"Content-Type": "application/pdf"}, ""
        )

    monkeypatch.setattr(scanner, "validate_public_url", lambda _url: True)
    monkeypatch.setattr(scanner, "_safe_get", fake_get)
    found = scanner.scan_site(
        "https://example.org/start", {"pdf"}, max_pages=3, max_depth=2,
        include_sitemap=False, render_js=False,
    )
    assert len(calls) == 2
    assert found == [{
        "url": "https://cdn.example.net/resource?id=42",
        "kind": "pdf",
        "page": "https://downloads.example.net/get?id=42",
    }]


def test_download_candidate_detection_avoids_profile_false_positive():
    from mediaharvester.scanner import is_download_candidate

    assert is_download_candidate("https://example.test/profile") is False
    assert is_download_candidate("https://example.test/account/profile-settings") is False
    assert is_download_candidate("https://downloads.example.net/get?id=42") is True
    assert is_download_candidate("https://example.test/page", label="Download PDF") is True
    assert is_download_candidate("https://example.test/page?file=report.pdf") is True


def test_external_download_detection_uses_anchor_text_and_accessibility_labels():
    from mediaharvester.scanner import _link_labels, is_download_candidate

    url = "https://cdn.example.net/get?id=42"
    html = '<a href="https://cdn.example.net/get?id=42" aria-label="Download PDF">Open</a>'
    labels = _link_labels(html, "https://example.org/page")
    assert labels[url]
    assert is_download_candidate(url, labels[url])


def test_scanner_follows_generic_external_link_when_anchor_says_download(monkeypatch):
    from mediaharvester import scanner

    calls = []

    class FakeResponse:
        def __init__(self, url, headers, body):
            self.url = url
            self.headers = headers
            self.text = body

    def fake_get(_session, url, **_kwargs):
        calls.append(url)
        if url == "https://example.org/start":
            return FakeResponse(
                url, {"Content-Type": "text/html"},
                '<a href="https://cdn.example.net/get?id=42">Download PDF</a>'
            )
        return FakeResponse(
            "https://cdn.example.net/fetch?id=42",
            {"Content-Type": "application/pdf"}, ""
        )

    monkeypatch.setattr(scanner, "validate_public_url", lambda _url: True)
    monkeypatch.setattr(scanner, "_safe_get", fake_get)
    found = scanner.scan_site(
        "https://example.org/start", {"pdf"}, max_pages=3, max_depth=2,
        include_sitemap=False, render_js=False,
    )

    assert calls == ["https://example.org/start", "https://cdn.example.net/get?id=42"]
    assert found == [{
        "url": "https://cdn.example.net/fetch?id=42",
        "kind": "pdf",
        "page": "https://example.org/start",
    }]


def test_scanner_identifies_large_media_from_headers_without_reading_file_body(monkeypatch):
    from mediaharvester import scanner

    calls = []
    closed = []

    class FakeResponse:
        def __init__(self, url, headers, body=b"", forbid_body=False):
            self.url = url
            self.headers = headers
            self.body = body
            self.forbid_body = forbid_body
            self._content = None

        def raise_for_status(self):
            pass

        def close(self):
            closed.append(self.url)

        def iter_content(self, _chunk_size):
            if self.forbid_body:
                raise AssertionError("crawler must not read a large media body")
            yield self.body

        @property
        def text(self):
            return (self._content or self.body).decode("utf-8")

    def fake_get(_session, url, **_kwargs):
        calls.append(url)
        if url == "https://example.org/start":
            return FakeResponse(
                url, {"Content-Type": "text/html"},
                b'<a href="https://cdn.example.net/get?id=7">Download image</a>',
            )
        return FakeResponse(
            url, {"Content-Type": "image/jpeg", "Content-Length": str(100 * 1024 * 1024)},
            forbid_body=True,
        )

    monkeypatch.setattr(scanner, "validate_public_url", lambda _url: True)
    monkeypatch.setattr(scanner, "_safe_get", fake_get)
    found = scanner.scan_site(
        "https://example.org/start", {"image"}, max_pages=3, max_depth=2,
        include_sitemap=False, render_js=False,
    )

    assert calls == ["https://example.org/start", "https://cdn.example.net/get?id=7"]
    assert found == [{
        "url": "https://cdn.example.net/get?id=7",
        "kind": "image",
        "page": "https://example.org/start",
    }]
    assert "https://cdn.example.net/get?id=7" in closed


def test_scanner_detects_octet_stream_using_content_disposition_filename(monkeypatch):
    from mediaharvester import scanner

    class FakeResponse:
        def __init__(self, url, headers, body=b""):
            self.url = url
            self.headers = headers
            self.body = body
            self._content = None

        def raise_for_status(self):
            pass

        def close(self):
            pass

        def iter_content(self, _chunk_size):
            yield self.body

        @property
        def text(self):
            return (self._content or self.body).decode("utf-8")

    def fake_get(_session, url, **_kwargs):
        if url == "https://example.org/start":
            return FakeResponse(
                url, {"Content-Type": "text/html"},
                b'<a href="https://cdn.example.net/get?id=7">Download report</a>',
            )
        return FakeResponse(
            url,
            {"Content-Type": "application/octet-stream",
             "Content-Disposition": 'attachment; filename="report.pdf"'},
        )

    monkeypatch.setattr(scanner, "validate_public_url", lambda _url: True)
    monkeypatch.setattr(scanner, "_safe_get", fake_get)
    found = scanner.scan_site(
        "https://example.org/start", {"pdf"}, max_pages=3, max_depth=2,
        include_sitemap=False, render_js=False,
    )

    assert found == [{
        "url": "https://cdn.example.net/get?id=7",
        "kind": "pdf",
        "page": "https://cdn.example.net/get?id=7",
    }]


def test_scanner_does_not_mistake_a_login_redirect_for_a_direct_image(monkeypatch):
    from mediaharvester import scanner

    class FakeResponse:
        def __init__(self, url, headers, body):
            self.url = url
            self.headers = headers
            self.body = body
            self._content = None

        def raise_for_status(self):
            pass

        def close(self):
            pass

        def iter_content(self, _chunk_size):
            yield self.body

        @property
        def text(self):
            return (self._content or self.body).decode("utf-8")

    def fake_get(_session, url, **_kwargs):
        if url == "https://example.org/start":
            return FakeResponse(
                url, {"Content-Type": "text/html"},
                b'<a href="https://cdn.example.net/get?id=7">Download photo</a>',
            )
        return FakeResponse(
            "https://accounts.example.net/sign-in",
            {"Content-Type": "text/html"},
            b"<html><body>Please sign in</body></html>",
        )

    monkeypatch.setattr(scanner, "validate_public_url", lambda _url: True)
    monkeypatch.setattr(scanner, "_safe_get", fake_get)
    found = scanner.scan_site(
        "https://example.org/start", {"image"}, max_pages=3, max_depth=2,
        include_sitemap=False, render_js=False,
    )

    assert found == []


def test_image_validation_rejects_html_page_that_contains_inline_svg(tmp_path: Path):
    from mediaharvester.downloader import _check_image_quality

    page = tmp_path / "login.html"
    page.write_text("<html><body><svg><path d='M0 0'/></svg>Please sign in</body></html>")
    with pytest.raises(ImageQualityFilterError, match="سلامة الصورة"):
        _check_image_quality(page, min_width=0, min_height=0, min_file_size_bytes=0)


def test_pdf_validation_rejects_html_login_page(tmp_path: Path):
    from mediaharvester.downloader import _check_pdf_content

    page = tmp_path / "login.pdf"
    page.write_text("<html><body>Please sign in</body></html>")
    with pytest.raises(ValueError, match="ليس ملف PDF"):
        _check_pdf_content(page)


def test_video_validation_rejects_html_login_page(tmp_path: Path):
    from mediaharvester.downloader import _check_video_content

    page = tmp_path / "login.mp4"
    page.write_text("<!doctype html><html><body>Please sign in</body></html>")
    with pytest.raises(ValueError, match="صفحة ويب"):
        _check_video_content(page, "video/mp4")


def test_video_validation_rejects_json_error_response(tmp_path: Path):
    from mediaharvester.downloader import _check_video_content

    page = tmp_path / "error.mp4"
    page.write_text('{"error":"authentication required"}')
    with pytest.raises(ValueError, match="HTML أو JSON"):
        _check_video_content(page, "application/json")

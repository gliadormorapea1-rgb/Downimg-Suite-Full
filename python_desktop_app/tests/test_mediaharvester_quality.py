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

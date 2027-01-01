from pathlib import Path
import json

from mediaharvester.hybrid_extractors import (
    extract_gallery_dl_urls,
    extract_rule_urls,
    take_rule_kind,
)


def test_linkcrawler_rules_extract_media_and_follow_links(tmp_path: Path):
    rules_path = tmp_path / "linkcrawler_rules.json"
    rules_path.write_text(json.dumps({
        "version": 1,
        "rules": [{
            "name": "test",
            "url_pattern": r"example\\.test",
            "extract": [
                {"target": "media", "kind": "image", "regex": r"""data-original=['"]([^'"]+)['"]"""},
                {"target": "link", "regex": r"""data-next=['"]([^'"]+)['"]"""}
            ]
        }]
    }), encoding="utf-8")

    html = '<div data-original="/assets/full" data-next="/page/2"></div>'
    media, links = extract_rule_urls(
        html, "https://example.test/gallery",
        lambda _url: None, rules_path=rules_path,
    )
    assert media == ["https://example.test/assets/full"]
    assert take_rule_kind(media[0]) == "image"
    assert links == ["https://example.test/page/2"]


def test_default_linkcrawler_rules_are_created_for_first_run(tmp_path: Path):
    from mediaharvester.hybrid_extractors import ensure_rules_file

    path = ensure_rules_file(tmp_path / "config" / "linkcrawler_rules.json")
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["rules"]


def test_gallery_dl_uses_url_extraction_mode_and_never_download_mode(monkeypatch):
    import subprocess
    from mediaharvester import hybrid_extractors

    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "https://cdn.example.test/photo.jpg\n", "")

    monkeypatch.setattr(hybrid_extractors.subprocess, "run", fake_run)
    monkeypatch.setattr(hybrid_extractors, "_gallery_dl_supports_url", lambda _url: True)
    monkeypatch.setattr(hybrid_extractors, "_probe_media_kind", lambda *_args: None)
    found = extract_gallery_dl_urls(
        "https://example.test/gallery",
        {"image"},
        lambda url: "image" if url.endswith(".jpg") else None,
        lambda _url: True,
    )
    assert found == [{
        "url": "https://cdn.example.test/photo.jpg",
        "kind": "image",
        "page": "https://example.test/gallery",
        "extractor": "gallery-dl",
    }]
    assert "--get-urls" in calls[0][0]
    assert "--download" not in calls[0][0]
    assert calls[0][1]["timeout"] == 45

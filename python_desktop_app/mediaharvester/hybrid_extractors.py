"""Optional site-aware extraction and configurable LinkCrawler-style rules.

gallery-dl is invoked only in URL-list mode; this module never asks it to download
files. All returned URLs are revalidated by the caller's public-URL policy.
"""
from __future__ import annotations

import json
import os
import re
import io
from contextlib import redirect_stdout
from threading import Lock
from html import unescape
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests


_GALLERY_DL_LOCK = Lock()


DEFAULT_RULES = {
    "version": 1,
    "description": "User-editable extraction rules. Patterns are Python regular expressions.",
    "rules": [
        {
            "name": "Common JavaScript media URL properties",
            "url_pattern": ".*",
            "extract": [
                {
                    "target": "media",
                    "kind": "auto",
                    "regex": r"""(?:original|full|download|image|media|file)(?:Url|URL|_url|_src)\s*[:=]\s*['"]([^'"]+)['"]"""
                },
                {
                    "target": "link",
                    "kind": "auto",
                    "regex": r"""(?:href|data-href|data-url|data-download-url)\s*=\s*['"]([^'"]+)['"]"""
                },
                {
                    "target": "link",
                    "kind": "auto",
                    "regex": r"""(?:window\.)?location(?:\.href)?\s*=\s*['"]([^'"]+)['"]"""
                },
                {
                    "target": "media",
                    "kind": "auto",
                    "regex": r"""['"](?:image|original|download|file)_url['"]\s*:\s*['"]([^'"]+)['"]"""
                }
            ]
        }
    ]
}


def default_rules_path() -> Path:
    """Return a stable per-user rules location, independent of the install folder."""
    if os.name == "nt":
        root = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return root / "DownimgSuite" / "MediaHarvester" / "linkcrawler_rules.json"


def ensure_rules_file(path: str | Path | None = None) -> Path:
    target = Path(path) if path else default_rules_path()
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(DEFAULT_RULES, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def _normalise_url(value: str, base_url: str) -> str:
    value = unescape(str(value or "").strip()).replace(r"\/", "/")
    value = value.replace(r"\u0026", "&").replace(r"\u003d", "=")
    return urljoin(base_url, value)


def extract_rule_urls(html: str, base_url: str, classify_url, rules_path=None):
    """Apply bounded user-defined extraction rules to HTML/embedded JSON/JS."""
    media, links = [], []
    try:
        path = ensure_rules_file(rules_path)
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return media, links

    rules = config.get("rules", []) if isinstance(config, dict) else []
    for rule in rules[:40]:
        if not isinstance(rule, dict):
            continue
        try:
            if not re.search(str(rule.get("url_pattern", ".*"))[:512], base_url, re.I):
                continue
        except re.error:
            continue
        for spec in rule.get("extract", [])[:24]:
            if not isinstance(spec, dict):
                continue
            pattern = str(spec.get("regex", ""))
            if not pattern or len(pattern) > 512:
                continue
            target = spec.get("target", "media")
            kind_hint = spec.get("kind", "auto")
            if target not in ("media", "link"):
                continue
            try:
                matches = re.finditer(pattern, html[:4 * 1024 * 1024], re.I)
                for match in list(matches)[:500]:
                    group = int(spec.get("group", 1))
                    try:
                        raw = match.group(group)
                    except (IndexError, ValueError):
                        continue
                    candidate = _normalise_url(raw, base_url)
                    parsed = urlparse(candidate)
                    if parsed.scheme not in ("http", "https") or not parsed.hostname:
                        continue
                    if target == "link":
                        links.append(candidate)
                    else:
                        kind = classify_url(candidate)
                        if kind is None and kind_hint in ("image", "video", "pdf"):
                            kind = kind_hint
                        if kind:
                            media.append((candidate, kind))
            except (re.error, ValueError, TypeError):
                continue

    # Preserve kind hints without changing the scanner's established return shape.
    media_result = []
    for url, kind in media:
        media_result.append(url)
        _RULE_KIND_CACHE[url] = kind
    return list(dict.fromkeys(media_result)), list(dict.fromkeys(links))


_RULE_KIND_CACHE: dict[str, str] = {}


def take_rule_kind(url: str):
    """Consume a media kind supplied by a custom rule, if one was specified."""
    return _RULE_KIND_CACHE.pop(url, None)


def _probe_media_kind(url: str, validate_public_url):
    current = url
    for _ in range(5):
        if not validate_public_url(current):
            return None
        try:
            response = requests.head(current, allow_redirects=False, timeout=8, headers={"User-Agent": "DownimgSuite/1.0"})
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("Location")
                response.close()
                if not location:
                    return None
                current = urljoin(current, location)
                continue
            content_type = response.headers.get("Content-Type", "").lower()
            response.close()
            if content_type.startswith("image/"):
                return "image"
            if content_type.startswith("video/"):
                return "video"
            if "application/pdf" in content_type:
                return "pdf"
            return None
        except requests.RequestException:
            return None
    return None


def _gallery_dl_supports_url(url: str) -> bool:
    try:
        from gallery_dl import extractor
        return extractor.find(url) is not None
    except Exception:
        return False


def _run_gallery_dl_url_job(url: str, timeout: int, validate_public_url) -> str:
    """Run gallery-dl's URL-only job while validating every requests redirect."""
    from gallery_dl import config, extractor, job

    output = io.StringIO()
    with _GALLERY_DL_LOCK:
        config.load()
        config.set(("extractor",), "timeout", max(5, int(timeout)))
        config.set(("extractor",), "retries", 1)
        config.set(("extractor",), "parent-session", True)
        site_extractor = extractor.find(url)
        if site_extractor is None:
            return ""
        session = requests.Session()
        original_send = session.send

        def guarded_send(request, **kwargs):
            if not validate_public_url(request.url):
                raise requests.RequestException("gallery-dl request blocked by public-URL policy")
            return original_send(request, **kwargs)

        # requests calls Session.send again for each redirect, so every hop is
        # checked, not just the initial gallery URL.
        session.send = guarded_send
        site_extractor.session = session
        try:
            with redirect_stdout(output):
                job.UrlJob(site_extractor).run()
        finally:
            session.close()
    return output.getvalue()


def extract_gallery_dl_urls(url: str, selected, classify_url, validate_public_url,
                            timeout: int = 45, max_results: int = 5000):
    """Use gallery-dl's site-specific extractors without delegating file downloads."""
    if classify_url(url) or not _gallery_dl_supports_url(url):
        return []
    try:
        # UrlJob is gallery-dl's own --get-urls job: it enumerates URLs only
        # and never writes media files. The Python API also works in PyInstaller.
        extracted_output = _run_gallery_dl_url_job(url, timeout, validate_public_url)
    except Exception:
        return []

    results, seen = [], set()
    for line in extracted_output.splitlines():
        candidate = line.strip()
        parsed = urlparse(candidate)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            continue
        if candidate in seen or not validate_public_url(candidate):
            continue
        seen.add(candidate)
        kind = classify_url(candidate) or _probe_media_kind(candidate, validate_public_url)
        # gallery-dl emits extracted file URLs; unknown extensions are still
        # probed rather than being blindly labelled as images.
        if kind in selected:
            results.append({"url": candidate, "kind": kind, "page": url, "extractor": "gallery-dl"})
        if len(results) >= max_results:
            break
    return results

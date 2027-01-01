"""Async recursive website crawler with Playwright JS rendering, async robots.txt, and pause/resume."""
import asyncio
import json
import os
import ssl
import sys
import urllib.robotparser
from collections import deque
from pathlib import Path
from typing import Callable, Deque, Dict, Set, Tuple
from urllib.parse import urljoin, urlparse

import aiohttp

try:
    import truststore
except ImportError:  # Optional fallback for older installations
    truststore = None

from crawler.url_utils import is_crawlable_html_url, is_same_site, normalize_url
from database.db import ImageDatabase
from downloader.image_downloader import ImageDownloader
from exporters.excel_exporter import export_csv, export_excel, export_json
from extractors.image_extractor import extract_images_and_links, IMAGE_EXT_RE
from mediaharvester.hybrid_extractors import (
    ensure_rules_file, extract_gallery_dl_urls, extract_rule_urls, take_rule_kind,
)
from utils.config import CrawlConfig
from utils.logging_setup import setup_logger
from utils.security import validate_public_url

def _classify_gallery_image(url: str):
    return "image" if IMAGE_EXT_RE.search(url or "") else None


def _gallery_dl_candidate(image_url: str, page_url: str, page_title: str = "") -> Dict:
    """Adapt a site-extractor URL to the existing caption/database schema."""
    return {
        "image_url": image_url,
        "source_webpage_url": page_url,
        "source_domain": urlparse(page_url).hostname or "",
        "page_title": page_title or "",
        "section_heading": "",
        "caption": "",
        "description": "",
        "surrounding_text": "",
        "alt_text": "",
        "title_attr": "",
        "extraction_method": "gallery_dl",
        "confidence_level": "Medium",
        "is_icon_or_logo": False,
        "source_license": "",
        "license_url": "",
        "tags": [],
    }


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


class WebsiteCrawler:
    def __init__(
        self,
        config: CrawlConfig,
        on_log: Callable[[str, str], None],
        on_progress: Callable[[Dict], None],
        on_image: Callable[[Dict], None],
    ):
        self.config = config
        self.on_log = on_log
        self.on_progress = on_progress
        self.on_image = on_image

        self.archive_root = Path(config.output_dir)
        self.images_dir = self.archive_root / "Images"
        self.db_dir = self.archive_root / "Database"
        self.exports_dir = self.archive_root / "Exports"
        self.state_file = self.db_dir / "crawl_state.json"

        self.logger = setup_logger(self.archive_root / "Logs")
        self.db = ImageDatabase(self.db_dir / "images.db")
        self.downloader = ImageDownloader(config, self.db, self.images_dir)

        self.queue: Deque[Tuple[str, int]] = deque()
        self.visited: Set[str] = set()
        self.queued: Set[str] = set()
        self.stats = {
            "discovered": 0,
            "processed": 0,
            "downloaded": 0,
            "duplicates": 0,
            "filtered": 0,
            "failed": 0,
        }
        self._pause = False
        self._stop = False
        self._rp = urllib.robotparser.RobotFileParser()
        self._robots_loaded = False

    def pause(self) -> None:
        self._pause = True

    def resume(self) -> None:
        self._pause = False

    def stop(self) -> None:
        self._stop = True

    def _emit_log(self, level: str, msg: str) -> None:
        getattr(self.logger, level if level in ("info", "warning", "error") else "info")(msg)
        self.on_log(level, msg)

    def _save_state(self) -> None:
        self.db_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "start_url": self.config.start_url,
            "queue": list(self.queue),
            "visited": list(self.visited),
            "stats": self.stats,
        }
        self.state_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def _load_state_if_available(self) -> bool:
        if not self.state_file.exists():
            return False
        data = json.loads(self.state_file.read_text(encoding="utf-8"))
        if data.get("start_url") != self.config.start_url:
            return False
        self.queue = deque((u, int(d)) for u, d in data.get("queue", []))
        self.visited = set(data.get("visited", []))
        self.queued = set(self.visited) | {u for u, _ in self.queue}
        self.stats = data.get("stats", self.stats)
        return len(self.queue) > 0

    async def _safe_fetch_text(
        self,
        session: aiohttp.ClientSession,
        raw_url: str,
        timeout_seconds: float,
        max_bytes: int = 4 * 1024 * 1024,
    ) -> Tuple[int, str, str, str]:
        """Fetch text while validating every redirect target against SSRF rules."""
        current_url = raw_url
        for _ in range(6):
            ok, reason = validate_public_url(current_url)
            if not ok:
                raise ValueError(reason or f"Blocked URL: {current_url}")
            timeout = aiohttp.ClientTimeout(total=timeout_seconds)
            async with session.get(current_url, timeout=timeout, allow_redirects=False) as resp:
                if resp.status in (301, 302, 303, 307, 308):
                    location = resp.headers.get("Location")
                    if not location:
                        return resp.status, resp.headers.get("Content-Type", "").lower(), "", current_url
                    current_url = urljoin(current_url, location)
                    continue
                content_type = resp.headers.get("Content-Type", "").lower()
                if resp.content_length is not None and resp.content_length > max_bytes:
                    raise ValueError(f"Response exceeds {max_bytes} byte limit.")
                body = await resp.content.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise ValueError(f"Response exceeds {max_bytes} byte limit.")
                charset = resp.charset or "utf-8"
                return resp.status, content_type, body.decode(charset, errors="replace"), current_url
        raise ValueError("Too many HTTP redirects.")

    def _robots_allows(self, url: str) -> bool:
        if not self.config.respect_robots or not self._robots_loaded:
            return True
        return self._rp.can_fetch("*", url)

    async def _load_robots_async(self, session: aiohttp.ClientSession, root: str) -> None:
        parsed = urlparse(root)
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        self._emit_log("info", f"Checking {robots_url} ...")
        try:
            status, _content_type, text, _final_url = await self._safe_fetch_text(
                session, robots_url, timeout_seconds=6, max_bytes=256 * 1024
            )
            if status == 200:
                self._rp.parse(text.splitlines())
                self._robots_loaded = True
                self._emit_log("info", "Loaded robots.txt rules successfully.")
            else:
                self._emit_log("warning", f"robots.txt returned HTTP {status}; continuing politely.")
        except Exception as exc:
            self._emit_log("warning", f"robots.txt unavailable ({exc}); continuing politely.")

    async def run(self, resume_saved: bool = False) -> None:
        if sys.platform.startswith("win"):
            try:
                asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            except Exception:
                pass

        self._emit_log("info", f"Validating target URL: {self.config.start_url}")
        ok, err = validate_public_url(self.config.start_url)
        if not ok:
            self._emit_log("error", err)
            return

        root = normalize_url(self.config.start_url)
        rules_path = ensure_rules_file()
        self._emit_log("info", f"Custom LinkCrawler rules file: {rules_path}")
        gallery_items = []
        try:
            gallery_items = await asyncio.to_thread(
                extract_gallery_dl_urls, root, {"image"}, _classify_gallery_image,
                lambda candidate: validate_public_url(candidate)[0],
            )
            if gallery_items:
                self._emit_log("info", f"gallery-dl found {len(gallery_items)} site-specific image URL(s).")
        except Exception as exc:
            self._emit_log("warning", f"gallery-dl unavailable for this site; using the general crawler: {exc}")
        if not (resume_saved and self._load_state_if_available()):
            self.queue.clear()
            self.visited.clear()
            self.queued.clear()
            self.queue.append((root, 0))
            self.queued.add(root)
            self.stats["discovered"] = 1

        self.on_progress(dict(self.stats))

        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/*,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,ar;q=0.8",
        }
        # Prefer the operating-system trust store on Windows. This is important
        # for managed PCs that install trusted inspection/root certificates there.
        # Certificate and hostname verification remain enabled; never use ssl=False.
        if truststore is not None and sys.platform.startswith("win"):
            ssl_context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        else:
            ssl_context = ssl.create_default_context()
        extra_ca = os.environ.get("SSL_CERT_FILE")
        if extra_ca:
            ssl_context.load_verify_locations(cafile=extra_ca)
        connector = aiohttp.TCPConnector(
            limit=max(4, self.config.concurrency * 2),
            ssl=ssl_context,
        )
        async with aiohttp.ClientSession(headers=headers, connector=connector) as session:
            if self.config.respect_robots:
                await self._load_robots_async(session, root)

            playwright_ctx = None
            browser = None
            if self.config.use_playwright:
                self._emit_log("info", "Launching Playwright Chromium browser...")
                try:
                    from playwright.async_api import async_playwright

                    playwright_ctx = await asyncio.wait_for(async_playwright().start(), timeout=15)
                    browser = await asyncio.wait_for(
                        playwright_ctx.chromium.launch(headless=True), timeout=20
                    )
                    self._emit_log("info", "Playwright Chromium browser ready.")
                except Exception as exc:
                    self._emit_log(
                        "warning",
                        f"Playwright unavailable ({exc}); falling back to fast HTTP fetching (aiohttp).",
                    )
                    browser = None

            try:
                while self.queue and self.stats["processed"] < self.config.max_pages:
                    if self._stop:
                        self._emit_log("warning", "Crawl stopped by user.")
                        break
                    if self._pause:
                        self._save_state()
                        self._emit_log("info", "Crawl paused; progress saved to crawl_state.json.")
                        await asyncio.sleep(0.3)
                        continue

                    url, depth = self.queue.popleft()
                    if url in self.visited:
                        continue
                    self.visited.add(url)

                    if not self._robots_allows(url):
                        self._emit_log("warning", f"Skipped by robots.txt: {url}")
                        continue

                    self._emit_log(
                        "info",
                        f"Fetching page ({self.stats['processed'] + 1}/{self.config.max_pages}, depth {depth}): {url}",
                    )
                    html = await self._fetch_html(session, browser, url)
                    if not html:
                        self.stats["processed"] += 1
                        self.on_progress(dict(self.stats))
                        continue

                    title, candidates, links = extract_images_and_links(html, url)
                    rule_media, rule_links = extract_rule_urls(html, url, _classify_gallery_image)
                    links.extend(rule_links)
                    existing_image_urls = {item.get("image_url") for item in candidates}
                    for image_url in rule_media:
                        rule_kind = take_rule_kind(image_url)
                        if rule_kind in (None, "image") and image_url not in existing_image_urls:
                            candidates.append(_gallery_dl_candidate(image_url, url, title))
                            existing_image_urls.add(image_url)
                    if url == root:
                        for item in gallery_items:
                            image_url = item["url"]
                            if image_url not in existing_image_urls:
                                candidates.append(_gallery_dl_candidate(image_url, root, title))
                                existing_image_urls.add(image_url)
                    self._emit_log(
                        "info",
                        f"Parsed '{title or url}': {len(candidates)} image candidate(s), {len(links)} link(s)",
                    )

                    if depth < self.config.max_depth:
                        for link in links:
                            norm = normalize_url(link)
                            if not norm or norm in self.queued:
                                continue
                            parsed = urlparse(norm)
                            path_query = (parsed.path + "?" + parsed.query).lower()
                            download_hint = any(token in path_query for token in (
                                "download", "attachment", "export", "getfile", "get-file",
                                "redirect", "file=", "media", "document", "تحميل", "تنزيل"
                            ))
                            direct_file = parsed.path.lower().endswith((
                                ".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif",
                                ".pdf", ".mp4", ".webm", ".mov", ".mkv", ".m3u8", ".mpd"
                            ))
                            if (
                                (is_same_site(norm, root) and is_crawlable_html_url(norm))
                                or (download_hint and is_crawlable_html_url(norm))
                                or direct_file
                            ):
                                safe, _reason = validate_public_url(norm)
                                if not safe:
                                    continue
                                self.queued.add(norm)
                                self.queue.append((norm, depth + 1))
                                self.stats["discovered"] += 1

                    sem = asyncio.Semaphore(max(1, self.config.concurrency))

                    async def _handle(cand: Dict):
                        async with sem:
                            status, record = await self.downloader.download_and_store(session, cand)
                            if status == "downloaded" and record:
                                self.stats["downloaded"] += 1
                                self._emit_log(
                                    "info",
                                    f"Saved {record['category']}/{record['local_filename']} "
                                    f"({record['width']}x{record['height']}, {record['extraction_method']}, {record['confidence_level']})",
                                )
                                self.on_image(record)
                            elif status == "duplicate":
                                self.stats["duplicates"] += 1
                                self._emit_log("info", f"Duplicate skipped (SHA-256): {cand['image_url']}")
                            elif status == "filtered":
                                self.stats["filtered"] += 1
                                reason = record.get("reason", "size/format/icon filter") if isinstance(record, dict) else "filtered"
                                self._emit_log("info", f"Filtered ({reason}): {cand['image_url']}")
                            elif status == "failed":
                                self.stats["failed"] += 1
                                reason = record.get("error", "download error") if isinstance(record, dict) else "download error"
                                self._emit_log("error", f"Image failed ({reason}): {cand['image_url']}")

                    if candidates:
                        await asyncio.gather(*[_handle(c) for c in candidates])

                    self.stats["processed"] += 1
                    self._save_state()
                    self.on_progress(dict(self.stats))
                    if self.queue and not self._stop:
                        await asyncio.sleep(max(0.0, self.config.delay_seconds))
            finally:
                if browser:
                    try:
                        await browser.close()
                    except Exception:
                        pass
                if playwright_ctx:
                    try:
                        await playwright_ctx.stop()
                    except Exception:
                        pass

        # Generate final exports automatically
        rows = self.db.get_export_rows()
        if rows:
            export_excel(rows, self.exports_dir / "images_index.xlsx")
            export_csv(rows, self.exports_dir / "images_index.csv")
            export_json(rows, self.exports_dir / "images_index.json")
            self._emit_log("info", f"Exports saved to {self.exports_dir}")
        if not self._pause and self.state_file.exists():
            self.state_file.unlink(missing_ok=True)
        self._emit_log(
            "info",
            f"Finished. Processed {self.stats['processed']} page(s), "
            f"downloaded {self.stats['downloaded']} unique image(s), "
            f"duplicates: {self.stats['duplicates']}, filtered: {self.stats['filtered']}, "
            f"failed: {self.stats['failed']}.",
        )

    async def _fetch_html(self, session: aiohttp.ClientSession, browser, url: str) -> str:
        # Use domcontentloaded + brief scroll/settle so pages with analytics never hang on networkidle
        if browser is not None:
            page = None
            try:
                page = await browser.new_page(user_agent=USER_AGENT)

                async def guard_browser_request(route):
                    request_url = route.request.url
                    safe, _reason = validate_public_url(request_url)
                    if safe:
                        await route.continue_()
                    else:
                        self._emit_log("warning", f"Blocked browser request to restricted URL: {request_url}")
                        await route.abort("blockedbyclient")

                await page.route("**/*", guard_browser_request)
                await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=self.config.request_timeout_seconds * 1000,
                )
                try:
                    # Trigger lazy-loaded images and bounded infinite-scroll feeds.
                    previous_height = 0
                    stable_rounds = 0
                    load_more_clicks = 0
                    scroll_limit = max(1, min(int(self.config.max_scrolls), 12))
                    for _ in range(scroll_limit):
                        height = await page.evaluate("document.body.scrollHeight")
                        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                        await page.wait_for_timeout(max(100, int(self.config.scroll_pause_ms)))
                        new_height = await page.evaluate("document.body.scrollHeight")
                        clicked = 0
                        if load_more_clicks < 5:
                            clicked = await page.evaluate("""() => {
                              const rx=/(load more|show more|more results|عرض المزيد|تحميل المزيد|المزيد)/i;
                              const items=[...document.querySelectorAll('button,[role=button]')].filter(e=>{
                                const r=e.getBoundingClientRect(),s=getComputedStyle(e);
                                return !e.disabled && r.width>0 && r.height>0 && s.visibility!=='hidden' && rx.test([e.innerText,e.getAttribute('aria-label'),e.title].join(' '));
                              }).slice(0,1);
                              for(const e of items)e.click();
                              return items.length;
                            }""")
                            if clicked:
                                load_more_clicks += clicked
                                await page.wait_for_timeout(500)
                        if new_height <= height or new_height == previous_height:
                            stable_rounds += 1
                        else:
                            stable_rounds = 0
                        previous_height = new_height
                        if stable_rounds >= 2 and not clicked:
                            break
                except Exception as exc:
                    self._emit_log("warning", f"Lazy-load scrolling ended early: {exc}")
                return await page.content()
            except Exception as exc:
                self._emit_log("warning", f"Playwright fetch failed ({exc}); retrying with HTTP fetch.")
            finally:
                if page is not None:
                    try:
                        await page.close()
                    except Exception:
                        pass
        try:
            status, ctype, body, final_url = await self._safe_fetch_text(
                session, url, timeout_seconds=self.config.request_timeout_seconds
            )
            if status == 200 and ("html" in ctype or "xml" in ctype or not ctype):
                return body
            self._emit_log("warning", f"HTTP {status} ({ctype or 'unknown'}) for {final_url}")
        except Exception as exc:
            self._emit_log("error", f"HTTP fetch failed for {url}: {exc}")
        return ""

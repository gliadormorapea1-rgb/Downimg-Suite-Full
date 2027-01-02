from __future__ import annotations
from collections import deque
from urllib.parse import urljoin, urlparse, urldefrag, unquote, parse_qsl
import ipaddress, json, re, socket, xml.etree.ElementTree as ET
import requests
from bs4 import BeautifulSoup
from .hybrid_extractors import extract_gallery_dl_urls, extract_rule_urls

UA = "MediaHarvester/1.1 (+respectful media collection)"
IMAGE_EXTS = {".jpg",".jpeg",".png",".webp",".avif",".gif",".bmp",".svg",".tif",".tiff"}
VIDEO_EXTS = {".mp4",".webm",".mov",".m4v",".mkv",".avi",".mpeg",".mpg",".m3u8",".mpd"}
AUDIO_EXTS = {".mp3",".m4a",".aac",".ogg",".oga",".opus",".wav",".flac",".aiff",".wma",".mid",".midi"}
VIDEO_HOSTS = ("youtube.com","youtu.be","vimeo.com","dailymotion.com","twitch.tv")

DOWNLOAD_PATH_TOKENS = {
    "download", "downloads", "attachment", "attachments", "export",
    "getfile", "get-file", "file", "files", "media", "document",
    "documents", "تحميل", "تنزيل",
}
DOWNLOAD_QUERY_KEYS = {"download", "file", "filename", "attachment", "media", "document", "url", "redirect"}

def is_download_candidate(url, label=""):
    parsed = urlparse(url)
    if classify_url(url):
        return True
    host_labels = set((parsed.hostname or "").lower().split("."))
    path_segments = {
        unquote(segment).strip().lower()
        for segment in parsed.path.split("/")
        if segment
    }
    query_keys = {key.lower() for key, _value in parse_qsl(parsed.query, keep_blank_values=True)}
    label_words = set(re.findall(r"[\w\u0600-\u06ff-]+", str(label).lower()))
    return bool(
        host_labels.intersection({"download", "downloads", "files"})
        or path_segments.intersection(DOWNLOAD_PATH_TOKENS)
        or query_keys.intersection(DOWNLOAD_QUERY_KEYS)
        or label_words.intersection(DOWNLOAD_PATH_TOKENS)
    )


def is_video_page(url):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    # yt-dlp can consume HLS/DASH manifests directly, not only video-site pages.
    if parsed.path.lower().endswith((".m3u8", ".mpd")):
        return True
    return any(host == h or host.endswith("." + h) for h in VIDEO_HOSTS)

def classify_url(url):
    path = urlparse(url).path.lower()
    suffix = next((e for e in IMAGE_EXTS | VIDEO_EXTS | AUDIO_EXTS | {".pdf"} if path.endswith(e)), "")
    if suffix in IMAGE_EXTS: return "image"
    if suffix == ".pdf": return "pdf"
    if suffix in VIDEO_EXTS: return "video"
    if suffix in AUDIO_EXTS: return "audio"
    return None

def is_stream_manifest(url, content_type=""):
    """Return True for HLS/DASH manifests, including extensionless CDN URLs."""
    path = urlparse(url).path.lower()
    mime = str(content_type or "").split(";", 1)[0].strip().lower()
    return path.endswith((".m3u8", ".mpd")) or mime in {
        "application/vnd.apple.mpegurl",
        "application/x-mpegurl",
        "audio/mpegurl",
        "audio/x-mpegurl",
        "application/dash+xml",
    }

def validate_public_url(url):
    p = urlparse(url)
    if p.scheme not in ("http","https") or not p.hostname or p.username or p.password: return False
    try:
        addresses = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80), type=socket.SOCK_STREAM)
        return bool(addresses) and all(ipaddress.ip_address(item[4][0].split("%")[0]).is_global for item in addresses)
    except (OSError, ValueError):
        return False

def _srcset_urls(value, base):
    candidates=[]
    for part in str(value or "").split(","):
        bits=part.strip().split()
        if not bits: continue
        score=0.0
        if len(bits)>1:
            descriptor=bits[1].lower()
            try:
                score=float(descriptor[:-1]) * (100000 if descriptor.endswith("w") else 1) if descriptor.endswith(("w","x")) else 0
            except ValueError: score=0
        candidates.append((score,urljoin(base,bits[0])))
    return [url for _,url in sorted(candidates, key=lambda item:item[0], reverse=True)]

def _close_response(response):
    close = getattr(response, "close", None)
    if callable(close):
        close()


def _read_response_body(response, max_bytes):
    length = response.headers.get("Content-Length")
    if length and length.isdigit() and int(length) > max_bytes:
        _close_response(response)
        raise ValueError("استجابة أكبر من الحد المسموح")
    chunks = []
    total = 0
    iterator = getattr(response, "iter_content", None)
    if not callable(iterator):
        return response
    for chunk in iterator(65536):
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            _close_response(response)
            raise ValueError("استجابة أكبر من الحد المسموح")
        chunks.append(chunk)
    response._content = b"".join(chunks)
    response._content_consumed = True
    return response


def _safe_get(session, url, timeout=25, max_bytes=4*1024*1024, read_body=True):
    """Validate every redirect; callers can inspect media headers without reading its body."""
    current_url = url
    for _hop in range(6):
        if not validate_public_url(current_url):
            raise ValueError("رفض طلب إلى عنوان غير عام أو غير صالح")
        response = session.get(
            current_url, timeout=timeout, allow_redirects=False, stream=True
        )
        if response.status_code in (301, 302, 303, 307, 308):
            location = response.headers.get("Location")
            _close_response(response)
            if not location:
                raise ValueError("تحويل HTTP لا يحتوي على عنوان وجهة")
            current_url = urljoin(current_url, location)
            continue
        response.raise_for_status()
        return _read_response_body(response, max_bytes) if read_body else response
    raise ValueError("تجاوز الطلب الحد المسموح من التحويلات")


def _sitemaps(root, session, limit=1500):
    p=urlparse(root); origin=f"{p.scheme}://{p.netloc}"
    queue=[origin+"/sitemap.xml",origin+"/sitemap_index.xml"]; seen=set(); pages=[]
    while queue and len(pages)<limit:
        url=queue.pop(0)
        if url in seen: continue
        seen.add(url)
        try:
            response=_safe_get(session,url,timeout=12,max_bytes=2*1024*1024)
            xml=ET.fromstring(response.content)
        except Exception: continue
        for node in xml.iter():
            if node.tag.lower().endswith("loc") and node.text:
                loc=node.text.strip()
                if loc.lower().endswith((".xml",".xml.gz")) and len(queue)<40: queue.append(loc)
                elif urlparse(loc).netloc.lower()==p.netloc.lower(): pages.append(loc)
    return pages[:limit]

def _link_labels(html, base):
    """Map extracted links to visible/accessibility labels for download detection."""
    soup = BeautifulSoup(html, "html.parser")
    labels = {}
    for element in soup.find_all(["a", "form", "button"]):
        attrs = ("href", "action", "formaction", "data-href", "data-download-url")
        label = " ".join(
            str(value) for value in (
                element.get_text(" ", strip=True),
                element.get("aria-label"),
                element.get("title"),
                element.get("download"),
            ) if value
        )
        if not label:
            continue
        for attr in attrs:
            value = element.get(attr)
            if value:
                target = urldefrag(urljoin(base, str(value).strip()))[0]
                labels[target] = (labels.get(target, "") + " " + label).strip()
    return labels


def _extract(html, base):
    soup=BeautifulSoup(html,"html.parser"); media=[]; links=[]
    image_attrs=("data-full","data-original","data-zoom-image","data-hi-res-src",
                 "data-large-file","data-src","data-lazy-src","src")
    for el in soup.find_all("img"):
        candidates=[]
        for rank,attr in enumerate(image_attrs):
            value=el.get(attr)
            if value: candidates.append(((1000-rank) if attr in image_attrs[:5] else (300-rank),urljoin(base,str(value).strip())))
        # A <picture> source can carry a larger asset than the nested <img>.
        picture=el.find_parent("picture")
        if picture:
            for source in picture.find_all("source"):
                for attr in ("data-original-srcset","data-srcset","srcset"):
                    values=_srcset_urls(source.get(attr),base)
                    for index,value in enumerate(values):
                        candidates.append((600-index,value))
        for attr in ("data-original-srcset","data-full-srcset","data-lazy-srcset","data-srcset","srcset"):
            values=_srcset_urls(el.get(attr),base)
            for index,value in enumerate(values):
                candidates.append((500-index,value))
        if candidates: media.append(max(candidates,key=lambda item:item[0])[1])
    for el in soup.find_all(True):
        tag=el.name.lower()
        if tag=="img": continue
        for attr in ("src","data-src","data-original","data-lazy-src","data-url","data-file","poster","href","data-href","data-download-url","data","action","formaction"):
            value=el.get(attr)
            if not value: continue
            target=urljoin(base,str(value).strip())
            if (tag=="a" and attr=="href") or attr in ("action","formaction","data-href","data-download-url"): links.append(target)
            else: media.append(target)
        onclick=el.get("onclick") or ""
        for value in re.findall(r"['\\\"]((?:https?:)?//[^'\\\"]+|/[^'\\\"]+)['\\\"]", onclick):
            links.append(urljoin(base, value))
        for attr in ("srcset","data-srcset","data-lazy-srcset","data-original-srcset"):
            media.extend(_srcset_urls(el.get(attr),base)[:1])
        style=el.get("style") or ""
        media.extend(urljoin(base,x.strip().strip(chr(34)+chr(39))) for x in re.findall(r"url\((.*?)\)",style,re.I))
    for form in soup.find_all("form"):
        action=form.get("action")
        if action: links.append(urljoin(base, str(action).strip()))
    for meta in soup.select('meta[http-equiv="refresh"]'):
        match=re.search(r"url\s*=\s*['\\\"]?([^'\\\"]+)", str(meta.get("content","")), re.I)
        if match: links.append(urljoin(base, match.group(1).strip()))
    for style in soup.find_all("style"):
        media.extend(urljoin(base,x.strip().strip(chr(34)+chr(39))) for x in re.findall(r"url\((.*?)\)",style.get_text(" "),re.I))
    for meta in soup.select('meta[property="og:image"],meta[name="twitter:image"],meta[property="twitter:image"]'):
        value=meta.get("content")
        if value: media.append(urljoin(base,value))
    return list(dict.fromkeys(media)),list(dict.fromkeys(links))

def detect_stream_protection(manifest_text, content_type=""):
    """Return safe DRM/encryption indicators only; never expose key or license URLs."""
    text = str(manifest_text or "").replace("\\n", "\n").replace("\\r", "\r")
    mime = str(content_type or "").split(";", 1)[0].strip().lower()
    upper = text.upper()
    if "#EXT-X-KEY" in upper:
        methods = re.findall(r"#EXT-X-KEY.*?METHOD\\s*=\\s*([A-Z0-9-]+)", upper, re.S)
        for method in methods:
            if method == "NONE":
                continue
            if method == "SAMPLE-AES":
                return {"protected": True, "format": "hls", "reason": "sample_aes"}
            if method == "AES-128":
                return {"protected": True, "format": "hls", "reason": "aes_128"}
            return {"protected": True, "format": "hls", "reason": "encrypted_segments"}
            if method == "NONE":
                continue
            if method == "SAMPLE-AES":
                return {"protected": True, "format": "hls", "reason": "sample_aes"}
            if method == "AES-128":
                return {"protected": True, "format": "hls", "reason": "aes_128"}
            return {"protected": True, "format": "hls", "reason": "encrypted_segments"}
    if "CONTENTPROTECTION" in upper or any(x in upper for x in (
        "URN:UUID:EDEF8BA9-79D6-4ACE-A3C8-27DCD51D21ED",
        "URN:UUID:9A04F079-9840-4286-AB92-E65BE0885F95",
        "URN:UUID:94CE86FB-07FF-4F43-ADFB-E6B2A6C08702",
    )):
        return {"protected": True, "format": "dash", "reason": "content_protection"}
    return {"protected": False, "format": "hls" if "#EXTM3U" in upper else ("dash" if "<MPD" in upper or mime == "application/dash+xml" else "unknown"), "reason": "no_encryption_marker"}


def _kind_from_network_response(url, headers):
    """Identify media returned by the browser even when its URL has no extension."""
    content_type = str(headers.get("content-type", "")).split(";", 1)[0].strip().lower()
    # A .m3u8 URL is ambiguous: an explicit audio playlist MIME must win
    # over the generic extension-based video classification.
    if content_type in {"audio/mpegurl", "audio/x-mpegurl"}:
        return "audio"
    kind = classify_url(url)
    if kind:
        return kind
    if content_type.startswith("image/"):
        return "image"
    if content_type.startswith("video/"):
        # MPEG-TS/fMP4 fragments are pieces of a stream, not standalone videos.
        if content_type in {"video/mp2t", "video/iso.segment"}:
            return None
        return "video"
    if content_type.startswith("audio/"):
        if content_type == "audio/iso.segment":
            return None
        if content_type == "audio/mp4":
            # audio/mp4 is also used for HLS fragments. Accept only a named track.
            disposition = str(headers.get("content-disposition", "")).lower()
            filename = disposition.split("filename=", 1)[-1].strip().strip('";') if "filename=" in disposition else ""
            if classify_url(filename) != "audio":
                return None
        return "audio"
    if content_type in {"audio/mpegurl", "audio/x-mpegurl"}:
        return "audio"
    if content_type in {
        "application/vnd.apple.mpegurl",
        "application/x-mpegurl",
        "application/dash+xml",
    }:
        return "video"
    return None

def _remember_network_media(queue, seen, url, kind, content_type="", limit=3000):
    """Deduplicate browser discoveries and bound memory on long/large pages."""
    if not url or not kind or url in seen or len(seen) >= limit:
        return False
    seen.add(url)
    queue.append((url, kind, str(content_type or "")))
    return True


PLAY_CONTROL_LABELS = {"play", "play video", "watch video", "تشغيل", "تشغيل الفيديو"}


def _play_control_script(limit=3):
    """Build a conservative script that activates only visible, exact play controls."""
    allowed = json.dumps(sorted(PLAY_CONTROL_LABELS), ensure_ascii=False)
    return f"""() => {{
      const allowed=new Set({allowed});
      const nodes=[...document.querySelectorAll('button,[role=button]')].filter(e=>{{
        const r=e.getBoundingClientRect(),s=getComputedStyle(e);
        const labels=[e.getAttribute('aria-label'),e.title,e.innerText]
          .filter(Boolean).map(x=>x.replace(/\\s+/g,' ').trim().toLowerCase());
        return !e.disabled && r.width>0 && r.height>0 &&
          s.display!=='none' && s.visibility!=='hidden' && labels.some(x=>allowed.has(x));
      }}).slice(0,{int(limit)});
      for(const e of nodes)e.click();
      return nodes.length;
    }}"""


def _frame_media_script():
    return """() => {
      const m=new Set();
      const add=v=>{if(!v||typeof v!=='string'||/^(data:|blob:|javascript:)/i.test(v))return;try{m.add(new URL(v,location.href).href)}catch(e){}};
      for(const e of document.querySelectorAll('audio,video,source,iframe,embed,object')) {
        for(const a of ['src','data','poster','data-src','data-url'])add(e.getAttribute(a));
      }
      for(const e of performance.getEntriesByType('resource'))add(e.name);
      return [...m];
    }"""

def _browser_extract(page,url,scroll_steps):
    page.goto(url,wait_until="domcontentloaded",timeout=30000)
    try: page.wait_for_load_state("networkidle",timeout=5000)
    except Exception: pass
    media=[]; links=[]; load_more_clicks=0
    for _ in range(max(1,min(scroll_steps,30))):
        data=page.evaluate("""() => {
          const m=new Set(),l=new Set();
          const add=(v,d=m)=>{if(!v||typeof v!=='string')return;v=v.trim();if(!v||/^(data:|blob:|javascript:)/i.test(v))return;try{d.add(new URL(v,location.href).href)}catch(e){}};
          const bestSrcset = s => {
            if(!s)return null;
            const items=s.split(',').map(x=>x.trim()).filter(Boolean).map(x=>{
              const p=x.split(/\\s+/); const d=p[1]||''; const n=parseFloat(d)||0;
              return {url:p[0],score:d.endsWith('w')?n*100000:n};
            }).sort((a,b)=>b.score-a.score);
            return items.length?items[0].url:null;
          };
          for(const e of document.querySelectorAll('img')) {
            let chosen=null;
            for(const a of ['data-full','data-original','data-zoom-image','data-hi-res-src','data-large-file','data-original-srcset','data-full-srcset','data-lazy-srcset','data-srcset','srcset','data-src','data-lazy-src']) {
              const v=e.getAttribute(a);
              if(!v)continue;
              chosen=a.toLowerCase().includes('srcset')?bestSrcset(v):v;
              if(chosen)break;
            }
            if(chosen)add(chosen,m); else if(e.currentSrc)add(e.currentSrc,m); else add(e.getAttribute('src'),m);
          }
          for(const e of document.querySelectorAll('audio,source,video,a,iframe,embed,object,input,button,form')) {
            const d=e.tagName==='A'?l:m;
            for(const a of ['src','href','poster','data-src','data-original','data-lazy-src','data-url','data-href','data-download-url','data-file','formaction','action','data'])add(e.getAttribute(a),d);
            for(const a of ['srcset','data-srcset','data-lazy-srcset','data-original-srcset','data-full-srcset'])add(bestSrcset(e.getAttribute(a)),m);
            const onclick=e.getAttribute('onclick')||'';
            for(const hit of onclick.matchAll(/https?:\\/\\/[^\\s'"`<>]+|['"]([^'"]+)['"]/g))add(hit[1]||hit[0],d);
          }
          for(const e of document.querySelectorAll('[style*="url("],style')){const s=e.getAttribute('style')||e.textContent||'';for(const x of s.matchAll(/url\\([\\s\\\\\"']*([^\\s\\\\\"')]+)[\\s\\\\\"']*\\)/gi))add(x[1],m);}
          for(const e of performance.getEntriesByType('resource'))add(e.name,m);
          for(const e of document.querySelectorAll('meta[property="og:image"],meta[name="twitter:image"]'))add(e.content,m);
          return {media:[...m],links:[...l]};
        }""")
        media.extend(data["media"]); links.extend(data["links"])
        # Activate only exact, visible play controls in child frames as well as
        # the main document. Never click generic overlays, ads, or consent buttons.
        activated = 0
        try:
            activated += page.evaluate(_play_control_script(3))
        except Exception:
            pass
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            try:
                activated += frame.evaluate(_play_control_script(2))
            except Exception:
                # Detached, blocked, or navigating frames are normal on complex sites.
                pass
        if activated:
            page.wait_for_timeout(1200)
        # Re-read child frames after activation: players often create their
        # <video> element or request the manifest only after the play click.
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            try:
                media.extend(frame.evaluate(_frame_media_script()) or [])
            except Exception:
                pass
        old=page.evaluate("document.documentElement.scrollHeight")
        page.evaluate("window.scrollTo(0,document.documentElement.scrollHeight)")
        page.wait_for_timeout(700)
        clicked=0
        if load_more_clicks < 5:
            clicked=page.evaluate("""() => {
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
                page.wait_for_timeout(500)
        if page.evaluate("document.documentElement.scrollHeight")==old and not clicked: break
    return list(dict.fromkeys(media)),list(dict.fromkeys(links))

def scan_site(start_url,selected,max_pages=100,max_depth=2,include_sitemap=True,progress=None,render_js=True,scroll_steps=8,on_discovered=None,should_stop=None):
    if not validate_public_url(start_url):
        host=urlparse(start_url).hostname or "(unknown)"
        try:
            socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise ValueError(f"تعذر حل اسم النطاق عبر DNS: {host} — {exc}") from exc
        raise ValueError("الرابط غير صالح أو يشير إلى عنوان محلي/خاص.")
    session=requests.Session(); session.headers.update({"User-Agent":UA})
    root=urlparse(start_url); queue=deque([(start_url,0,start_url)]); visited=set(); found={}
    # robots.txt is intentionally not fetched or parsed: the user selected
    # unrestricted crawling, so its Disallow rules do not filter page URLs.
    if include_sitemap: queue.extend((u,0,start_url) for u in _sitemaps(start_url,session))
    browser=None; context=None; page=None
    network_media=[]
    network_media_seen=set()
    protected_streams=[]
    def observe_response(response):
        try:
            media_kind=_kind_from_network_response(response.url,response.headers)
            response_type = response.headers.get("content-type", "")
            path = urlparse(response.url).path.lower()
            if path.endswith((".m3u8", ".mpd")) or "mpegurl" in response_type.lower() or "dash+xml" in response_type.lower():
                try:
                    protection = detect_stream_protection(response.text(), response_type)
                    if protection["protected"] and protection not in protected_streams:
                        protected_streams.append(protection)
                except Exception:
                    pass
            if media_kind and validate_public_url(response.url):
                _remember_network_media(
                    network_media, network_media_seen, response.url, media_kind,
                    response.headers.get("content-type", ""),
                )
        except Exception:
            # A failed or opaque browser response must not stop the page scan.
            pass
    def add_found(media_url,kind,page_url,content_type=""):
        if kind not in selected: return
        item={"url":media_url,"kind":kind,"page":page_url}
        if content_type:
            item["content_type"]=content_type
        if media_url not in found:
            found[media_url]=item
            if on_discovered: on_discovered(item)
    if selected:
        try:
            specialized = extract_gallery_dl_urls(start_url, selected, classify_url, validate_public_url)
            for item in specialized:
                add_found(item["url"], item["kind"], start_url)
            if progress and specialized:
                progress(0, len(found), f"gallery-dl: استخراج متخصص اكتشف {len(specialized)} ملفًا")
        except Exception as exc:
            if progress:
                progress(0, len(found), f"gallery-dl غير متاح لهذا الرابط؛ سيستمر الزاحف العام: {exc}")
    if render_js:
        try:
            from playwright.sync_api import sync_playwright
            browser=sync_playwright().start(); context=browser.chromium.launch(headless=True); page=context.new_page(user_agent=UA)
            # Observe actual browser responses: many players request manifests or
            # extensionless CDN URLs that are absent from the original HTML.
            page.on("response", observe_response)
            def guard_request(route):
                if validate_public_url(route.request.url):
                    route.continue_()
                else:
                    route.abort("blockedbyclient")
            page.route("**/*", guard_request)
        except Exception:
            if browser:
                try: browser.stop()
                except Exception: pass
            browser=context=page=None
    try:
        while queue and len(visited)<max_pages:
            if should_stop is not None and should_stop():
                break
            url,depth,source_page=queue.popleft(); url=urldefrag(url)[0]
            if url in visited: continue
            visited.add(url)
            if "video" in selected and is_video_page(url):
                add_found(url,"video",source_page or url)
            try:
                response=_safe_get(session,url,timeout=25,max_bytes=4*1024*1024,read_body=False)
            except (requests.RequestException, ValueError) as exc:
                if progress:
                    progress(len(visited), len(found), f"{url} — تعذر جلب الصفحة: {exc}")
                continue
            direct=classify_url(response.url)
            ctype=response.headers.get("Content-Type","").lower()
            if not direct:
                if "application/pdf" in ctype: direct="pdf"
                elif ctype.startswith("image/"): direct="image"
                elif ctype.startswith("video/"): direct="video"
                elif ctype.startswith("audio/") and not is_stream_manifest(response.url, ctype): direct="audio"
            if not direct and "octet-stream" in ctype:
                disposition=response.headers.get("Content-Disposition","")
                match=re.search(r"filename\*?=(?:UTF-8'')?[\"']?([^;\"']+)",disposition,re.I)
                if match: direct=classify_url(unquote(match.group(1).strip()))
            if direct:
                _close_response(response)
                if direct in selected: add_found(response.url,direct,source_page or url)
                continue
            if "html" not in ctype and not ctype.startswith("text/") and ctype:
                _close_response(response)
                continue
            try:
                _read_response_body(response,4*1024*1024)
            except (requests.RequestException, ValueError) as exc:
                _close_response(response)
                if progress: progress(len(visited),len(found),f"{url} — {exc}")
                continue
            body=response.text
            if "html" not in ctype and not body.lstrip().startswith("<"):
                _close_response(response)
                continue
            media,links=_extract(body,response.url)
            link_labels=_link_labels(body,response.url)
            rule_media,rule_links=extract_rule_urls(body,response.url,classify_url)
            links.extend(rule_links)
            if page:
                try:
                    dynamic_media,dynamic_links=_browser_extract(page,url,scroll_steps)
                    media.extend(dynamic_media); links.extend(dynamic_links)
                except Exception: pass
            # Drain response discoveries after the page has had time to execute.
            if network_media:
                pending_network=network_media[:]
                network_media.clear()
                for network_url,network_kind,network_content_type in pending_network:
                    if network_kind in selected:
                        add_found(network_url,network_kind,url,network_content_type)
            for raw in media:
                absolute=urljoin(response.url,raw); kind=classify_url(absolute)
                if "video" in selected and is_video_page(absolute): kind="video"
                if kind in selected: add_found(absolute,kind,url)
            for raw, rule_kind in rule_media:
                absolute=urljoin(response.url,raw); kind=classify_url(absolute) or rule_kind
                if kind in selected: add_found(absolute,kind,url)
            for raw in links:
                absolute=urldefrag(urljoin(response.url,raw))[0]
                kind=classify_url(absolute)
                if kind in selected:
                    add_found(absolute,kind,url)
                elif "video" in selected and is_video_page(absolute):
                    add_found(absolute,"video",url)
                elif depth<max_depth and absolute not in visited and (
                    urlparse(absolute).netloc.lower()==root.netloc.lower()
                    or is_download_candidate(absolute,link_labels.get(absolute,""))
                ):
                    queue.append((absolute,depth+1,url))
            if progress: progress(len(visited),len(found),url)
            if protected_streams and progress:
                labels = sorted({item["reason"] for item in protected_streams})
                progress(len(visited), len(found), "تجربة DRM: تم رصد مؤشرات تشفير/حماية في بث الوسائط (" + ", ".join(labels) + ")؛ لم يتم استخراج مفاتيح أو طلب تراخيص.")
                protected_streams.clear()
    finally:
        if context:
            try: context.close()
            except Exception: pass
        if browser:
            try: browser.stop()
            except Exception: pass
        session.close()
    return list(found.values())

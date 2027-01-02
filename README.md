# Downimg Suite Full

Downimg Suite Full combines the Downimg web crawler and the Windows desktop tools (Downimg Next and MediaHarvester) in one repository.

## Components

- **Web application**: React + Vite interface with an Express/Node backend.
- **Crawler**: discovers image sources, metadata and downloadable media.
- **Unified Windows desktop app**: one Downimg Suite window with two tabs: DownimgNext and MediaHarvester.
- **Archive workflow**: stores discovered media and metadata in organized archives.

## Requirements

- Node.js 22 or newer
- Python 3.11 (Windows desktop tools)
- Windows 10/11 for desktop packaging

## Web development

```bash
npm install
npm run dev
```

Validation and production build:

```bash
npm run typecheck
npm test
npm run build
npm start
```

## Windows desktop

Open PowerShell or Command Prompt in `python_desktop_app`:

```bat
python -m pip install -r requirements.txt
python -m pytest -q tests
build_windows.bat
```

The Windows Actions workflow builds one `DownimgSuite.exe` containing both tools and the Inno Setup installer, then uploads the installer and portable app folder as a workflow artifact. The installer reuses the previous Downimg Suite installation directory (same AppId), closes the running app before updating, and does not remove user downloads or settings stored outside the application directory. The Windows installer is self-contained: end users do not need to install Python or fetch runtime dependencies separately. The installer also installs a standalone updater and a Start Menu shortcut named **Check for Downimg Suite updates**. Tagged releases publish a full baseline archive and, after the first release, a hash-verified delta ZIP containing only files changed since the immediately previous release. The updater applies that patch in place, backs up files during the operation, and preserves user data outside the app directory. If an update is skipped or no matching delta exists, use the full installer from the release page. The first 1.2.2 installation is the updater baseline; later releases can be applied incrementally. CI downloads build dependencies on the GitHub runner, not on the user's PC.

### MediaHarvester

- Crawls ordinary HTML and optional JavaScript-rendered pages, sitemaps, lazy-loaded images, and bounded “Load more” controls.
- Combines generic HTML extraction, Gallery-dl URL extraction, and editable per-user LinkCrawler rules.
- Supports 1–8 parallel downloads (configurable in the UI), selected-PDF downloads, and a persistent SQLite job queue.
- Resumes interrupted HTTP downloads when the server supports byte ranges; verifies range responses and stores SHA-256 hashes.
- Validates downloaded image/PDF/video content, deduplicates identical completed files by media kind and SHA-256, and keeps filename collisions separate rather than overwriting another file.
- Image quality limits are configurable; set a limit to `0` to disable that specific filter.

The default MediaHarvester output folder is `Downloads/MediaHarvester`. Its queue database and resumable partial files are stored under the selected output folder.

## Security notes

- Only HTTP and HTTPS URLs are accepted by the web crawler.
- Local, private, link-local, loopback, multicast, metadata and documentation IP ranges are rejected.
- Redirects are handled manually and each redirect target is validated before the next request.
- Embedded URL credentials are rejected.
- Archive path components and download filenames are sanitized.

The crawler does not bypass authentication or paywalls. MediaHarvester does not fetch or apply `robots.txt` rules; this is not permission to ignore site terms or access restrictions. Only download media that you are authorized to access and retain.

## Continuous integration

- **Web quality checks** runs TypeScript checks, Node tests and the production build.
- **Build Windows EXE** runs the Python test suite and packages the Windows applications and installer.

## Configuration

Copy `.env.example` to `.env` and set only the integrations you intend to use. Never commit API keys, cookies, credentials, or private datasets.

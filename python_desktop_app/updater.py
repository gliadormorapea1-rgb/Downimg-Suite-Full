from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

REPOSITORY = "gliadormorapea1-rgb/Downimg-Suite-Full"
API_LATEST = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
APP_PROCESS = "DownimgSuite.exe"


def _request(url: str, destination: Path | None = None):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "DownimgSuite-Updater/1.0", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        if destination is not None:
            with destination.open("wb") as output:
                shutil.copyfileobj(response, output, length=1024 * 1024)
            return destination
        return response.read()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_relative(value: str) -> Path:
    pure = PurePosixPath(value)
    if pure.is_absolute() or not pure.parts or any(part in ("", ".", "..") for part in pure.parts):
        raise ValueError(f"مسار غير آمن داخل حزمة التحديث: {value}")
    if ":" in pure.parts[0] or "\\" in value:
        raise ValueError(f"مسار غير آمن داخل حزمة التحديث: {value}")
    return Path(*pure.parts)


def _close_application():
    subprocess.run(
        ["taskkill", "/IM", APP_PROCESS, "/T", "/F"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    time.sleep(1)


def apply_patch(install_dir: Path, archive: Path, expected_from: str, expected_to: str | None = None):
    with zipfile.ZipFile(archive) as package:
        try:
            manifest = json.loads(package.read("patch.json"))
        except (KeyError, json.JSONDecodeError) as exc:
            raise ValueError("حزمة التحديث لا تحتوي على بيان صالح.") from exc
        if manifest.get("schema") != 1 or manifest.get("from_version") != expected_from:
            raise ValueError("هذه الحزمة لا تطابق إصدار البرنامج المثبت أو إصدار البيان.")
        if expected_to is not None and manifest.get("to_version") != expected_to:
            raise ValueError("إصدار التحديث داخل الحزمة لا يطابق أحدث إصدار معلن.")
        files = manifest.get("files")
        deleted = manifest.get("deleted", [])
        if not isinstance(files, list) or not isinstance(deleted, list):
            raise ValueError("بيان التحديث غير صالح.")

        staged = {}
        for item in files:
            relative = _safe_relative(item["path"])
            payload = package.read("files/" + relative.as_posix())
            digest = hashlib.sha256(payload).hexdigest()
            if digest != item.get("sha256"):
                raise ValueError(f"فشل التحقق من سلامة الملف: {relative}")
            staged[relative] = payload

    for value in deleted:
        _safe_relative(value)

    backup_root = Path(tempfile.mkdtemp(prefix="downimg-update-backup-"))
    changed = set(staged) | {_safe_relative(value) for value in deleted}
    try:
        for relative in changed:
            current = install_dir / relative
            if current.is_file():
                backup = backup_root / relative
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(current, backup)

        for relative, payload in staged.items():
            target = install_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + ".update-tmp")
            temporary.write_bytes(payload)
            os.replace(temporary, target)

        for value in deleted:
            target = install_dir / _safe_relative(value)
            if target.is_file():
                target.unlink()

    except Exception:
        for relative in changed:
            target = install_dir / relative
            backup = backup_root / relative
            if backup.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup, target)
            elif relative in staged and target.is_file():
                target.unlink()
        raise
    finally:
        shutil.rmtree(backup_root, ignore_errors=True)


def main():
    if os.name != "nt":
        print("يعمل محدث Downimg Suite على Windows فقط.")
        return 1

    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.withdraw()
    install_dir = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parent
    version_file = install_dir / "version.json"
    if not version_file.is_file():
        messagebox.showerror("Downimg Suite", "تعذر العثور على ملف إصدار البرنامج. أعد تثبيت النسخة الكاملة أولًا.")
        return 1

    try:
        current = str(json.loads(version_file.read_text(encoding="utf-8"))["version"])
        release = json.loads(_request(API_LATEST).decode("utf-8"))
        latest = str(release.get("tag_name", "")).removeprefix("v")
        if not latest or latest == current:
            messagebox.showinfo("Downimg Suite", f"أنت تستخدم أحدث إصدار ({current}).")
            return 0
        asset_name = f"DownimgSuite-Delta-{current}-to-{latest}.zip"
        asset = next((item for item in release.get("assets", []) if item.get("name") == asset_name), None)
        if asset is None:
            messagebox.showwarning(
                "Downimg Suite",
                f"يوجد إصدار أحدث ({latest})، لكن لا توجد حزمة تحديث مباشرة من {current}.\n"
                "يلزم تنزيل ملف التثبيت الكامل من صفحة الإصدارات.",
            )
            subprocess.Popen(["cmd", "/c", "start", "", release.get("html_url", "")])
            return 2

        if not messagebox.askyesno(
            "تحديث Downimg Suite",
            f"الإصدار المثبت: {current}\nالإصدار الجديد: {latest}\n\n"
            "احفظ أي عمل مفتوح أولًا. سيُغلق البرنامج، ثم تُنزّل الملفات المتغيرة فقط مع الاحتفاظ بالتنزيلات والإعدادات. متابعة؟",
        ):
            return 0

        with tempfile.TemporaryDirectory(prefix="downimg-suite-update-") as temporary:
            archive = Path(temporary) / "update.zip"
            _request(asset["browser_download_url"], archive)
            _close_application()
            apply_patch(install_dir, archive, current, latest)

        messagebox.showinfo("Downimg Suite", f"تم تحديث البرنامج إلى الإصدار {latest}.")
        executable = install_dir / APP_PROCESS
        if executable.is_file():
            subprocess.Popen([str(executable)], cwd=str(install_dir))
        return 0
    except Exception as exc:
        messagebox.showerror("فشل التحديث", f"لم يتم إكمال التحديث.\n{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

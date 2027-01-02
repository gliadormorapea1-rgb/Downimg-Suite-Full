from __future__ import annotations

import json
from pathlib import Path
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.build_delta import build_delta
from updater import apply_patch


def test_delta_contains_only_changed_and_new_files_and_deletions(tmp_path: Path):
    base = tmp_path / "base"
    target = tmp_path / "target"
    base.mkdir()
    target.mkdir()
    (base / "version.json").write_text('{"version":"1.2.2"}', encoding="utf-8")
    (target / "version.json").write_text('{"version":"1.2.3"}', encoding="utf-8")
    (base / "unchanged.bin").write_bytes(b"same")
    (target / "unchanged.bin").write_bytes(b"same")
    (base / "changed.bin").write_bytes(b"old")
    (target / "changed.bin").write_bytes(b"new")
    (target / "new.bin").write_bytes(b"new file")
    (base / "removed.bin").write_bytes(b"remove")

    output = tmp_path / "delta.zip"
    manifest = build_delta(base, target, "1.2.2", "1.2.3", output)

    assert {item["path"] for item in manifest["files"]} == {"changed.bin", "new.bin", "version.json"}
    assert manifest["deleted"] == ["removed.bin"]
    with zipfile.ZipFile(output) as archive:
        names = set(archive.namelist())
    assert names == {"patch.json", "files/changed.bin", "files/new.bin", "files/version.json"}


def test_apply_delta_updates_files_and_deletes_only_listed_files(tmp_path: Path):
    install = tmp_path / "installed"
    install.mkdir()
    (install / "keep-user-data.txt").write_text("preserve")
    (install / "old.txt").write_text("old")
    (install / "remove.txt").write_text("remove")
    archive_path = tmp_path / "delta.zip"
    payload = b"updated"
    import hashlib
    manifest = {
        "schema": 1,
        "from_version": "1.2.2",
        "to_version": "1.2.3",
        "files": [{"path": "old.txt", "sha256": hashlib.sha256(payload).hexdigest()},
                  {"path": "new.txt", "sha256": hashlib.sha256(b"new").hexdigest()}],
        "deleted": ["remove.txt"],
    }
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("patch.json", json.dumps(manifest))
        archive.writestr("files/old.txt", payload)
        archive.writestr("files/new.txt", b"new")

    apply_patch(install, archive_path, "1.2.2")

    assert (install / "old.txt").read_bytes() == payload
    assert (install / "new.txt").read_bytes() == b"new"
    assert not (install / "remove.txt").exists()
    assert (install / "keep-user-data.txt").read_text() == "preserve"


def test_apply_delta_rejects_path_traversal_before_writing(tmp_path: Path):
    install = tmp_path / "installed"
    install.mkdir()
    archive_path = tmp_path / "malicious.zip"
    manifest = {
        "schema": 1,
        "from_version": "1.2.2",
        "to_version": "1.2.3",
        "files": [{"path": "../outside.txt", "sha256": "0" * 64}],
        "deleted": [],
    }
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("patch.json", json.dumps(manifest))
        archive.writestr("files/../outside.txt", b"bad")

    try:
        apply_patch(install, archive_path, "1.2.2")
    except ValueError as exc:
        assert "مسار غير آمن" in str(exc)
    else:
        raise AssertionError("Path traversal was not rejected")
    assert not (tmp_path / "outside.txt").exists()

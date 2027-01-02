from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import zipfile


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def files(root: Path):
    return {p.relative_to(root).as_posix(): p for p in root.rglob("*") if p.is_file()}


def build_delta(base: Path, target: Path, from_version: str, to_version: str, output: Path):
    for directory, expected in ((base, from_version), (target, to_version)):
        version_path = directory / "version.json"
        if not version_path.is_file():
            raise ValueError(f"Missing version metadata: {version_path}")
        actual = str(json.loads(version_path.read_text(encoding="utf-8")).get("version", ""))
        if actual != expected:
            raise ValueError(f"Version mismatch in {directory}: expected {expected}, found {actual}")
    old, new = files(base), files(target)
    changed = [
        {"path": name, "sha256": digest(path)}
        for name, path in sorted(new.items())
        if name not in old or digest(path) != digest(old[name])
    ]
    deleted = sorted(set(old) - set(new))
    manifest = {
        "schema": 1,
        "from_version": from_version,
        "to_version": to_version,
        "files": changed,
        "deleted": deleted,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        archive.writestr("patch.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for item in changed:
            archive.write(new[item["path"]], "files/" + item["path"])
    return manifest


def main():
    parser = argparse.ArgumentParser(description="Build a hash-verified Downimg Suite delta package.")
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--from-version", required=True)
    parser.add_argument("--to-version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = build_delta(args.base, args.target, args.from_version, args.to_version, args.output)
    print(f"Delta contains {len(result['files'])} changed/new files and {len(result['deleted'])} deletions.")
    print(f"Archive: {args.output} ({args.output.stat().st_size} bytes)")


if __name__ == "__main__":
    main()

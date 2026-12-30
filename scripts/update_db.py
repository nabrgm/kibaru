#!/usr/bin/env python3
"""Download or update the standalone ORTM SQLite archive (zero external deps)."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
import sys
import urllib.request
from pathlib import Path

DEFAULT_BASE_URL = "https://saama-ortm-search-163817033744.us-central1.run.app"
GITHUB_RELEASE_BASE = "https://github.com/nabrgm/kibaru/releases/download/data-latest"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def fetch_json(url: str, timeout: int = 30) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "kibaru-updater/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def download_file(url: str, dest: Path, expected_size: int = 0) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "ortm-search-updater/1.0"})
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    with urllib.request.urlopen(req, timeout=300) as r, tmp.open("wb") as out:
        total = int(r.headers.get("Content-Length") or expected_size or 0)
        done = 0
        last_pct = -1
        while True:
            chunk = r.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if total > 0:
                pct = int((done * 100) / total)
                if pct >= last_pct + 5 or done == total:
                    last_pct = pct
                    mb_done = done / (1024 * 1024)
                    mb_tot = total / (1024 * 1024)
                    print(f"\rDownloading archive: {mb_done:.1f} / {mb_tot:.1f} MB ({pct}%)", end="", flush=True)
            else:
                mb_done = done / (1024 * 1024)
                print(f"\rDownloading archive: {mb_done:.1f} MB", end="", flush=True)
    print()
    os.replace(tmp, dest)


def main() -> int:
    data_dir = Path(os.environ.get("ORTM_DATA_DIR", "data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    sqlite_path = Path(os.environ.get("ORTM_SQLITE_PATH", str(data_dir / "ortm_archive.sqlite")))
    gz_path = Path(os.environ.get("ORTM_GZIP_PATH", str(data_dir / "ortm_archive.sqlite.gz")))
    manifest_local = data_dir / "manifest.json"

    base_url = os.environ.get("ORTM_DATA_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    candidates = [
        (f"{base_url}/api/manifest", f"{base_url}/download/ortm_archive.sqlite.gz"),
        (f"{base_url}/manifest.json", f"{base_url}/ortm_archive.sqlite.gz"),
        (f"{GITHUB_RELEASE_BASE}/manifest.json", f"{GITHUB_RELEASE_BASE}/ortm_archive.sqlite.gz"),
    ]

    manifest = None
    dl_url = None
    for m_url, g_url in candidates:
        try:
            manifest = fetch_json(m_url)
            dl_url = g_url
            print(f"Fetched manifest from {m_url}")
            break
        except Exception as exc:
            print(f"Skipping {m_url}: {exc}")

    if not manifest or not dl_url:
        print("ERROR: Could not fetch ORTM archive manifest from any mirror.", file=sys.stderr)
        return 1

    expected_gz_sha = str(manifest.get("gzip_sha256") or "").strip().lower()
    expected_sq_sha = str(manifest.get("sqlite_sha256") or "").strip().lower()
    if sqlite_path.exists() and manifest_local.exists():
        try:
            cur = json.loads(manifest_local.read_text(encoding="utf-8"))
            if expected_sq_sha and cur.get("sqlite_sha256") == expected_sq_sha:
                print(
                    f"Already up to date ({manifest.get('story_count', 0):,} stories, "
                    f"latest {manifest.get('max_date', '')})."
                )
                return 0
        except Exception:
            pass

    print(
        f"Updating ORTM archive: {manifest.get('story_count', 0):,} stories "
        f"({manifest.get('min_date', '')} -> {manifest.get('max_date', '')})"
    )
    download_file(dl_url, gz_path, int(manifest.get("gzip_size_bytes") or 0))

    if expected_gz_sha:
        actual_gz_sha = sha256_file(gz_path)
        if actual_gz_sha != expected_gz_sha:
            print(f"ERROR: SHA-256 mismatch for {gz_path} (got {actual_gz_sha}, expected {expected_gz_sha})", file=sys.stderr)
            return 1
        print("SHA-256 verified (gzip).")

    tmp_sqlite = sqlite_path.with_suffix(".sqlite.tmp")
    print(f"Decompressing to {sqlite_path}...")
    with gzip.open(gz_path, "rb") as f_in, tmp_sqlite.open("wb") as f_out:
        shutil.copyfileobj(f_in, f_out, length=1024 * 1024)

    if expected_sq_sha:
        actual_sq_sha = sha256_file(tmp_sqlite)
        if actual_sq_sha != expected_sq_sha:
            tmp_sqlite.unlink(missing_ok=True)
            print(f"ERROR: SHA-256 mismatch for sqlite (got {actual_sq_sha}, expected {expected_sq_sha})", file=sys.stderr)
            return 1
        print("SHA-256 verified (sqlite).")

    os.replace(tmp_sqlite, sqlite_path)
    manifest_local.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Done! {sqlite_path} ready ({manifest.get('story_count', 0):,} stories).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

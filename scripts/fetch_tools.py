"""Fetch and verify external native tools from VNForge-tools releases via tools.json.

This standalone build/dev helper is NEVER imported by the VNForge runtime application.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import urllib.error
import urllib.request
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOLS_REPO = "KaffuAlcaid/VNForge-tools"
DEFAULT_MANIFEST_URL = (
    f"https://github.com/{TOOLS_REPO}/releases/latest/download/tools.json"
)
RAW_MANIFEST_FALLBACK = (
    f"https://raw.githubusercontent.com/{TOOLS_REPO}/main/tools.json"
)
ZIPBALL_FALLBACK = (
    f"https://codeload.github.com/{TOOLS_REPO}/zip/refs/heads/main"
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def http_download(url: str, dst: Path) -> None:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "VNForge-fetch-tools/1.0"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp, dst.open("wb") as out:
        shutil.copyfileobj(resp, out)


def safe_extract_zip(
    zf: zipfile.ZipFile,
    dest: Path,
    strip_top_prefix: str | None = None,
    allowed_roots: set[str] | None = None,
) -> None:
    dest_resolved = dest.resolve()
    for info in zf.infolist():
        if info.is_dir():
            continue
        rel_str = info.filename.replace("\\", "/")
        if strip_top_prefix and rel_str.startswith(strip_top_prefix):
            rel_str = rel_str[len(strip_top_prefix) :]
        rel_str = rel_str.lstrip("/")
        if not rel_str:
            continue
        top = rel_str.split("/", 1)[0]
        if allowed_roots is not None and top not in allowed_roots and not rel_str.endswith(".txt"):
            continue
        if rel_str in {"README.md", ".gitignore", ".gitattributes"}:
            continue
        target = (dest_resolved / rel_str).resolve()
        if not target.is_relative_to(dest_resolved):
            raise RuntimeError(f"Unsafe zip path rejected: {info.filename}")
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info, "r") as src, target.open("wb") as out:
            shutil.copyfileobj(src, out)


def verify_binaries(dest: Path, manifest: dict, selected_keys: list[str]) -> int:
    packages = manifest.get("packages", {})
    checked = 0
    for key in selected_keys:
        pkg = packages.get(key)
        if not pkg:
            raise KeyError(f"Package '{key}' missing from tools.json")
        for rel_path, expected_hash in pkg.get("binaries", {}).items():
            fp = dest / rel_path
            if not fp.is_file():
                raise FileNotFoundError(f"Expected binary missing after extract: {fp}")
            actual_hash = sha256_file(fp)
            if actual_hash.lower() != expected_hash.lower():
                raise ValueError(
                    f"SHA-256 mismatch for {rel_path}: expected {expected_hash}, got {actual_hash}"
                )
            checked += 1
    return checked


def fetch_tools(dest: Path, tag: str | None, only: str | None, manifest_url: str | None) -> None:
    if manifest_url:
        primary_url = manifest_url
    elif tag:
        primary_url = f"https://github.com/{TOOLS_REPO}/releases/download/{tag}/tools.json"
    else:
        primary_url = DEFAULT_MANIFEST_URL

    with tempfile.TemporaryDirectory(prefix="vnforge-tools-") as tmp:
        tmp_dir = Path(tmp)
        manifest_file = tmp_dir / "tools.json"
        used_fallback = False

        try:
            print(f"[1/3] Fetching manifest: {primary_url}")
            http_download(primary_url, manifest_file)
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and not tag and not manifest_url:
                print("[INFO] No published Release found yet; falling back to main tools.json + binary SHA-256 verification.")
                http_download(RAW_MANIFEST_FALLBACK, manifest_file)
                used_fallback = True
            else:
                raise

        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        packages = manifest.get("packages", {})
        selected_keys = [only] if only else list(packages.keys())
        for key in selected_keys:
            if key not in packages:
                raise SystemExit(f"Unknown package key '{key}'. Available: {', '.join(packages)}")

        stage_dir = tmp_dir / "stage"
        stage_dir.mkdir(parents=True, exist_ok=True)

        if not used_fallback:
            targets = [packages[only]] if only else [manifest["bundle"]]
            for item in targets:
                arc_name = item["filename"]
                arc_url = item["url"]
                arc_path = tmp_dir / arc_name
                print(f"[2/3] Downloading {arc_name} ({arc_url})...")
                http_download(arc_url, arc_path)
                actual_sha = sha256_file(arc_path)
                expected_sha = item["sha256"]
                if actual_sha.lower() != expected_sha.lower():
                    raise ValueError(
                        f"Archive SHA-256 mismatch for {arc_name}: expected {expected_sha}, got {actual_sha}"
                    )
                with zipfile.ZipFile(arc_path, "r") as zf:
                    safe_extract_zip(zf, stage_dir)
        else:
            arc_path = tmp_dir / "repo-main.zip"
            print(f"[2/3] Downloading snapshot {ZIPBALL_FALLBACK}...")
            http_download(ZIPBALL_FALLBACK, arc_path)
            allowed = {
                packages[k]["exe"].split("/", 1)[0]
                for k in selected_keys
            }
            with zipfile.ZipFile(arc_path, "r") as zf:
                names = zf.namelist()
                prefix = names[0].split("/", 1)[0] + "/" if names and "/" in names[0] else None
                safe_extract_zip(zf, stage_dir, strip_top_prefix=prefix, allowed_roots=allowed)

        checked = verify_binaries(stage_dir, manifest, selected_keys)
        print(f"[3/3] Verified SHA-256 for {checked} native executable/DLL files.")

        dest.mkdir(parents=True, exist_ok=True)
        for item in stage_dir.iterdir():
            target = dest / item.name
            if item.is_dir():
                if target.exists():
                    shutil.rmtree(target)
                shutil.copytree(item, target)
            else:
                shutil.copy2(item, target)
        print(f"[DONE] Installed verified tools into {dest}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download and SHA-256-verify external unpackers from VNForge-tools."
    )
    parser.add_argument(
        "--dest",
        type=Path,
        default=REPO_ROOT / "tools",
        help="Target directory to place extracted tools (default: ./tools)",
    )
    parser.add_argument(
        "--tag",
        type=str,
        default=None,
        help="Specific VNForge-tools release tag (default: latest release)",
    )
    parser.add_argument(
        "--only",
        choices=["dynamic_kirikiri", "static_cli"],
        default=None,
        help="Fetch only a single tool package instead of the full bundle",
    )
    parser.add_argument(
        "--manifest-url",
        type=str,
        default=None,
        help="Override tools.json URL",
    )
    args = parser.parse_args()
    fetch_tools(args.dest, args.tag, args.only, args.manifest_url)


if __name__ == "__main__":
    main()

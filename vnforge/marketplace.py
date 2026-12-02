"""Decentralized VNForge plugin marketplace client, SHA-256 verifier, and safe installer."""

from __future__ import annotations

from collections.abc import Callable
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
from threading import Event
import zipfile

from .api.v1 import check_api_compatibility
from .loader import MANAGER, PluginManifest, parse_plugin_manifest, plugins_root
from .media import Cancelled, check

DEFAULT_REGISTRY_URL = (
    "https://raw.githubusercontent.com/KaffuAlcaid/VNForge-registry/main/dist/index.json"
)
MAX_INDEX_BYTES = 16 * 1024 * 1024
MAX_PLUGIN_ZIP_BYTES = 256 * 1024 * 1024


@dataclass(frozen=True)
class RegistryVersion:
    version: str
    min_api: str
    download_url: str
    sha256: str
    size: int = 0
    changelog: str = ""


@dataclass(frozen=True)
class RegistryEntry:
    id: str
    name: str
    author: str
    description: str
    homepage: str
    license: str
    runtime: str  # "python" | "bridge"
    trust_tier: str  # "official" | "verified" | "community"
    tags: tuple[str, ...]
    versions: tuple[RegistryVersion, ...]

    def latest_compatible(self) -> RegistryVersion | None:
        for v in self.versions:
            ok, _ = check_api_compatibility(v.min_api)
            if ok:
                return v
        return self.versions[0] if self.versions else None


def version_tuple(v: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", v)]
    return tuple(nums) if nums else (0,)


def _split_url(url: str) -> tuple[bool, str, int, str]:
    m = re.match(r"^(https?)://([^/:]+)(?::(\d+))?(/.*)?$", url.strip(), re.I)
    if not m:
        raise ValueError(f"不支持的 URL 格式：{url}")
    is_https = m.group(1).lower() == "https"
    host = m.group(2)
    port = int(m.group(3)) if m.group(3) else (443 if is_https else 80)
    path = m.group(4) or "/"
    return is_https, host, port, path


def _winhttp_get_bytes(
    url: str,
    stop: Event,
    progress: Callable[[int, int], None] | None,
    max_bytes: int,
    timeout_ms: int = 20000,
) -> bytes:
    """Zero-dependency HTTPS fetcher via Windows native WinHTTP (supports system proxy & TLS 1.3)."""
    winhttp = ctypes.windll.winhttp

    winhttp.WinHttpOpen.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    winhttp.WinHttpOpen.restype = wintypes.HANDLE
    winhttp.WinHttpSetTimeouts.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    winhttp.WinHttpSetTimeouts.restype = wintypes.BOOL
    winhttp.WinHttpConnect.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.WORD, wintypes.DWORD]
    winhttp.WinHttpConnect.restype = wintypes.HANDLE
    winhttp.WinHttpOpenRequest.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    winhttp.WinHttpOpenRequest.restype = wintypes.HANDLE
    winhttp.WinHttpSendRequest.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_size_t,
    ]
    winhttp.WinHttpSendRequest.restype = wintypes.BOOL
    winhttp.WinHttpReceiveResponse.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    winhttp.WinHttpReceiveResponse.restype = wintypes.BOOL
    winhttp.WinHttpQueryHeaders.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
         ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    winhttp.WinHttpQueryHeaders.restype = wintypes.BOOL
    winhttp.WinHttpQueryDataAvailable.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    winhttp.WinHttpQueryDataAvailable.restype = wintypes.BOOL
    winhttp.WinHttpReadData.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    winhttp.WinHttpReadData.restype = wintypes.BOOL
    winhttp.WinHttpCloseHandle.argtypes = [wintypes.HANDLE]
    winhttp.WinHttpCloseHandle.restype = wintypes.BOOL

    is_https, host, port, path = _split_url(url)
    check(stop)

    # WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY = 4 (Windows 8.1+); fallback to DEFAULT_PROXY = 0
    session = winhttp.WinHttpOpen("VNForge-PluginClient/1.0", 4, None, None, 0)
    if not session:
        session = winhttp.WinHttpOpen("VNForge-PluginClient/1.0", 0, None, None, 0)
    if not session:
        raise OSError("无法初始化系统 WinHTTP 会话")

    conn = None
    req = None
    try:
        winhttp.WinHttpSetTimeouts(session, timeout_ms, timeout_ms, timeout_ms, timeout_ms)
        conn = winhttp.WinHttpConnect(session, host, port, 0)
        if not conn:
            raise OSError(f"无法连接到服务器：{host}:{port}")

        flags = 0x00800000 if is_https else 0  # WINHTTP_FLAG_SECURE
        req = winhttp.WinHttpOpenRequest(conn, "GET", path, None, None, None, flags)
        if not req:
            raise OSError("无法创建 HTTP 请求句柄")

        if not winhttp.WinHttpSendRequest(req, None, 0, None, 0, 0, 0):
            raise OSError(f"网络请求发送失败（请检查网络连接或系统代理）：{host}")
        check(stop)
        if not winhttp.WinHttpReceiveResponse(req, None):
            raise OSError(f"未收到服务器响应：{host}")

        # Query HTTP status code: WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER = 19 | 0x20000000
        status = wintypes.DWORD(0)
        sz = wintypes.DWORD(ctypes.sizeof(wintypes.DWORD))
        idx = wintypes.DWORD(0)
        if winhttp.WinHttpQueryHeaders(req, 19 | 0x20000000, None, ctypes.byref(status), ctypes.byref(sz), ctypes.byref(idx)):
            if status.value >= 400:
                raise OSError(f"服务器返回 HTTP {status.value}：{url}")

        # Optional Content-Length: WINHTTP_QUERY_CONTENT_LENGTH | WINHTTP_QUERY_FLAG_NUMBER = 5 | 0x20000000
        total_len = wintypes.DWORD(0)
        sz2 = wintypes.DWORD(ctypes.sizeof(wintypes.DWORD))
        idx2 = wintypes.DWORD(0)
        total = int(total_len.value) if winhttp.WinHttpQueryHeaders(
            req, 5 | 0x20000000, None, ctypes.byref(total_len), ctypes.byref(sz2), ctypes.byref(idx2)
        ) else 0

        out = bytearray()
        avail = wintypes.DWORD(0)
        read_cnt = wintypes.DWORD(0)
        while True:
            check(stop)
            if not winhttp.WinHttpQueryDataAvailable(req, ctypes.byref(avail)):
                raise OSError("读取网络响应流失败")
            n = int(avail.value)
            if n == 0:
                break
            chunk_sz = min(n, 65536)
            buf = ctypes.create_string_buffer(chunk_sz)
            if not winhttp.WinHttpReadData(req, buf, chunk_sz, ctypes.byref(read_cnt)):
                raise OSError("读取网络数据包中断")
            got = int(read_cnt.value)
            if got == 0:
                break
            out.extend(buf.raw[:got])
            if len(out) > max_bytes:
                raise ValueError(f"下载内容超出安全体积上限（{max_bytes // (1024 * 1024)} MiB）")
            if progress is not None:
                progress(len(out), total)
        return bytes(out)
    finally:
        if req:
            winhttp.WinHttpCloseHandle(req)
        if conn:
            winhttp.WinHttpCloseHandle(conn)
        winhttp.WinHttpCloseHandle(session)


def fetch_url_bytes(
    url: str,
    stop: Event,
    *,
    progress: Callable[[int, int], None] | None = None,
    max_bytes: int = MAX_PLUGIN_ZIP_BYTES,
) -> bytes:
    """Download bytes from ``url`` (supports file:// for local testing and http/https)."""
    u = url.strip()
    check(stop)
    if u.lower().startswith("file://"):
        from urllib.parse import unquote, urlsplit

        parts = urlsplit(u)
        if parts.netloc not in ("", "localhost"):
            raise ValueError("file:// 仅支持本地文件")
        local_path = unquote(parts.path)
        local_p = Path(local_path.lstrip("/") if os.name == "nt" else local_path)
        if local_p.stat().st_size > max_bytes:
            raise ValueError("本地包超出体积限制")
        data = local_p.read_bytes()
        check(stop)
        if len(data) > max_bytes:
            raise ValueError("本地包超出体积限制")
        if progress:
            progress(len(data), len(data))
        return data
    if os.name == "nt":
        return _winhttp_get_bytes(u, stop, progress, max_bytes)
    import urllib.request

    req = urllib.request.Request(u, headers={"User-Agent": "VNForge-PluginClient/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        out = bytearray()
        while True:
            check(stop)
            chunk = resp.read(65536)
            if not chunk:
                break
            out.extend(chunk)
            if len(out) > max_bytes:
                raise ValueError("下载内容超出体积上限")
            if progress:
                progress(len(out), total)
        return bytes(out)


def parse_registry_index(raw_bytes: bytes) -> list[RegistryEntry]:
    data = json.loads(raw_bytes.decode("utf-8"))
    items = data.get("plugins", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    entries: list[RegistryEntry] = []
    for item in items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        vers: list[RegistryVersion] = []
        raw_vers = item.get("versions", ())
        if not raw_vers and item.get("download_url") and item.get("sha256"):
            raw_vers = [item]
        for rv in raw_vers:
            if not isinstance(rv, dict):
                continue
            dl = str(rv.get("download_url", "")).strip()
            sha = str(rv.get("sha256", "")).strip().lower()
            if not dl or not re.fullmatch(r"[0-9a-f]{64}", sha):
                continue
            vers.append(
                RegistryVersion(
                    version=str(rv.get("version", "0.1.0")).strip(),
                    min_api=str(rv.get("min_api", rv.get("api_version", "1.0"))).strip(),
                    download_url=dl,
                    sha256=sha,
                    size=int(rv.get("size", 0)),
                    changelog=str(rv.get("changelog", "")).strip(),
                )
            )
        if not vers:
            continue
        vers.sort(key=lambda v: version_tuple(v.version), reverse=True)
        entries.append(
            RegistryEntry(
                id=str(item["id"]).strip(),
                name=str(item.get("name") or item["id"]).strip(),
                author=str(item.get("author", "未知作者")).strip(),
                description=str(item.get("description", "")).strip(),
                homepage=str(item.get("homepage", "")).strip(),
                license=str(item.get("license", "")).strip(),
                runtime=str(item.get("runtime", "python")).strip().lower(),
                trust_tier=str(item.get("trust_tier", "community")).strip().lower(),
                tags=tuple(str(t) for t in item.get("tags", ())),
                versions=tuple(vers),
            )
        )
    return entries


def fetch_registry(url: str, stop: Event) -> list[RegistryEntry]:
    raw = fetch_url_bytes(url or DEFAULT_REGISTRY_URL, stop, max_bytes=MAX_INDEX_BYTES)
    return parse_registry_index(raw)


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> Path:
    """Extract plugin zip safely (preventing Zip-Slip) and return folder containing plugin.json."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            norm = PurePosixPath(info.filename.replace("\\", "/"))
            if norm.is_absolute() or ".." in norm.parts or any(":" in p for p in norm.parts):
                raise ValueError(f"压缩包包含不安全的路径：{info.filename}")
        zf.extractall(dest_dir)

    if (dest_dir / "plugin.json").is_file():
        return dest_dir
    subdirs = [p for p in dest_dir.iterdir() if p.is_dir() and not p.name.startswith(".")]
    if len(subdirs) == 1 and (subdirs[0] / "plugin.json").is_file():
        return subdirs[0]
    for sub in subdirs:
        if (sub / "plugin.json").is_file():
            return sub
    raise ValueError("压缩包内未找到 plugin.json 清单文件")


def install_plugin_from_zip_bytes(
    zip_bytes: bytes,
    *,
    expected_id: str = "",
    expected_sha256: str = "",
    expected_runtime: str = "",
    expected_version: str = "",
) -> PluginManifest:
    """Verify SHA-256, validate plugin.json & API version, and atomically install into plugins/<id>."""
    actual_sha = hashlib.sha256(zip_bytes).hexdigest().lower()
    if expected_sha256 and actual_sha != expected_sha256.strip().lower():
        raise ValueError(
            f"SHA-256 校验失败，安装包可能已被篡改！\n预期：{expected_sha256[:16]}…\n实际：{actual_sha[:16]}…"
        )

    root = plugins_root()
    root.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix=".stage-", dir=root) as tmp:
        work = Path(tmp)
        zpath = work / "pkg.zip"
        zpath.write_bytes(zip_bytes)
        unpack_dir = work / "unpacked"
        unpack_dir.mkdir()
        plugin_src = _safe_extract_zip(zpath, unpack_dir)
        manifest = parse_plugin_manifest(plugin_src / "plugin.json")

        if expected_runtime and manifest.runtime != expected_runtime:
            raise ValueError("插件包运行形态与索引不一致，已停止安装")
        if expected_version and manifest.version != expected_version:
            raise ValueError("插件包版本与索引不一致，已停止安装")

        if expected_id and manifest.id != expected_id:
            raise ValueError(
                f"插件包内部 id ({manifest.id}) 与注册表声明 ({expected_id}) 不一致"
            )
        ok, reason = check_api_compatibility(manifest.min_api)
        if not ok:
            raise ValueError(reason)

        target_dir = root / manifest.id
        backup_dir = work / "old_backup"
        if target_dir.exists():
            os.replace(target_dir, backup_dir)
        try:
            os.replace(plugin_src, target_dir)
        except Exception:
            if backup_dir.exists() and not target_dir.exists():
                os.replace(backup_dir, target_dir)
            raise

    MANAGER.set_enabled(manifest.id, True)
    MANAGER.reload()
    return manifest


def install_plugin_from_file(zip_path: Path) -> PluginManifest:
    p = Path(zip_path)
    if not p.is_file():
        raise FileNotFoundError(f"找不到插件压缩包：{p}")
    if p.stat().st_size > MAX_PLUGIN_ZIP_BYTES:
        raise ValueError("本地插件压缩包超过 256 MiB 体积上限")
    return install_plugin_from_zip_bytes(p.read_bytes())


def uninstall_plugin(plugin_id: str) -> None:
    target = plugins_root() / plugin_id
    if target.is_dir():
        shutil.rmtree(target)
    MANAGER.reload()

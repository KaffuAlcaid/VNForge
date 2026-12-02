from __future__ import annotations

from array import array
import hashlib
import os
import struct
import subprocess
import tempfile
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from PIL import Image, ImageOps


class Cancelled(Exception):
    pass


def check(stop: Event):
    if stop.is_set():
        raise Cancelled()


def process(args, cwd, stop, timeout):
    """Run a noninteractive adapter; keep only a bounded tail of diagnostics."""
    check(stop)
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(
            [str(a) for a in args],
            cwd=cwd,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            deadline = time.monotonic() + timeout
            while proc.poll() is None:
                check(stop)
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"{Path(args[0]).name} 超时（{timeout} 秒）")
                stop.wait(0.08)
            if proc.returncode:
                log.seek(max(0, log.tell() - 900))
                detail = log.read().decode("utf-8", "replace").strip()
                raise RuntimeError(
                    f"{Path(args[0]).name} 退出码 {proc.returncode}：{detail}"
                )
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()


def _decode_krkr_crypt_text(data: bytes, *, prefix: bool = False) -> str:
    """Decode KiriKiri2/Z native text scrambling/compression (\xfe\xfe<mode>\xff\xfe)."""
    if len(data) < 5 or data[:2] != b"\xfe\xfe" or data[3:5] != b"\xff\xfe":
        return ""
    mode = data[2]
    try:
        if mode == 2:
            if len(data) < 21:
                return ""
            _, raw_len = struct.unpack_from("<QQ", data, 5)
            if raw_len > 64 * 1024 * 1024:
                return ""
            payload = (
                zlib.decompressobj().decompress(data[21:], 4096)
                if prefix
                else zlib.decompress(data[21:])
            )
            payload = payload[: len(payload) - (len(payload) % 2)]
            return payload.decode("utf-16-le", "replace")
        if mode in (0, 1):
            raw = data[5 : 4101 if prefix else len(data)]
            raw = raw[: len(raw) - (len(raw) % 2)]
            units = array("H")
            units.frombytes(raw)
            if os.sys.byteorder != "little":
                units.byteswap()
            if mode == 0:
                for idx, ch in enumerate(units):
                    if ch >= 0x20:
                        units[idx] = ch ^ (((ch & 0xFE) << 8) ^ 1)
            else:
                for idx, ch in enumerate(units):
                    units[idx] = ((ch & 0xAAAA) >> 1) | ((ch & 0x5555) << 1)
            if os.sys.byteorder != "little":
                units.byteswap()
            return units.tobytes().decode("utf-16-le", "replace")
    except (zlib.error, struct.error, UnicodeError, ValueError):
        return ""
    return ""


def decode(data: bytes, *, prefix: bool = False) -> str:
    if data.startswith(b"\xfe\xfe") and len(data) >= 5 and data[3:5] == b"\xff\xfe":
        s = _decode_krkr_crypt_text(data, prefix=prefix)
        if s and not any(ord(c) < 32 and c not in "\r\n\t" for c in s[:512]):
            return s
        return ""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        encs = ["utf-16"]
    elif b"\0" in data[:256]:
        a, b = data[:256:2], data[1:256:2]
        if max(a.count(0), b.count(0)) < max(2, len(a) // 5):
            return ""
        encs = ["utf-16-le" if b.count(0) > a.count(0) else "utf-16-be"]
    else:
        encs = ["utf-8-sig", "cp932", "gb18030"]
    import codecs

    for enc in encs:
        try:
            s = codecs.getincrementaldecoder(enc)().decode(data, final=not prefix)
            if any(ord(c) < 32 and c not in "\r\n\t" for c in s[:512]):
                return ""
            return s
        except UnicodeError:
            continue
    return ""


def sniff(b: bytes, suffix: str = "") -> str:
    for k in (b"TLG0", b"TLG5", b"TLG6"):
        if b.startswith(k + b".0\0"):
            return k.decode()
    if b.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if b.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if b.startswith(b"BM"):
        return "BMP"
    if b.startswith(b"RIFF") and b[8:12] == b"WEBP":
        return "WEBP"
    if b.startswith((b"PSB\0", b"mdf\0", b"PIMG")):
        return "PSB/PIMG" if not b.startswith(b"mdf\0") else "MDF"
    s = decode(b, prefix=True).lstrip()
    if s.startswith("#layer_type\t"):
        return "TABLE"
    if s:
        return "TEXT"
    from .loader import MANAGER

    if custom := MANAGER.sniff_custom_image(b, suffix):
        return custom
    return "UNKNOWN"


def app_dir() -> Path:
    if getattr(os.sys, "frozen", False):
        return Path(os.sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def data_root() -> Path:
    return app_dir() / "data"


def sanitize_folder_name(name: str) -> str:
    import re

    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    if not cleaned or re.match(
        r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", cleaned, re.I
    ):
        return "workspace"
    return cleaned[:100]


def folder_tag(target: str | Path) -> str:
    p = Path(target).resolve()
    root = data_root().resolve()
    if p != root and p.is_relative_to(root):
        rel = p.relative_to(root).parts
        if rel and rel[0] not in ("_shared", "settings.ini"):
            return sanitize_folder_name(rel[0])
    if p.is_dir():
        raw = p.name or p.drive.rstrip(":") or "workspace"
    else:
        raw = p.parent.name or p.stem or "workspace"
    return sanitize_folder_name(raw)


def project_data_dir(target: str | Path) -> Path:
    if isinstance(target, str) and not ("/" in target or "\\" in target or ":" in target):
        return data_root() / sanitize_folder_name(target)
    return data_root() / folder_tag(target)


def unpacked_dir(target: str | Path, archive_stem: str = "") -> Path:
    base = project_data_dir(target) / "unpacked"
    return base / sanitize_folder_name(archive_stem) if archive_stem else base


def cache_dir(target: str | Path | None = None) -> Path:
    if target:
        return project_data_dir(target) / "cache"
    return data_root() / "_shared" / "cache"


@dataclass(frozen=True)
class Asset:
    source: Path
    png: Path
    size: tuple[int, int]
    thumb: Path

    def open_image(self):
        return Image.open(self.png)

    def open_thumb(self):
        return Image.open(self.thumb)


def validate_size(size):
    w, h = size
    if min(w, h) < 1 or max(w, h) > 30000 or w * h > 48_000_000:
        raise ValueError(f"图像尺寸超出支持范围：{w} × {h}")


def cache_entry(f, cache, stop):
    check(stop)
    digest = hashlib.sha256(b"VNForge RGBA native v1")
    with f.open("rb") as h:
        while part := h.read(1024 * 1024):
            check(stop)
            digest.update(part)
    key = digest.hexdigest()
    base = cache / key[:2]
    png, thumb = base / (key + ".png"), base / (key + "-thumb.png")
    if png.is_file() and thumb.is_file():
        try:
            with Image.open(png) as im:
                validate_size(im.size)
                return Asset(f, png, im.size, thumb), png, thumb
        except (ValueError, OSError):
            pass
    return None, png, thumb


_worker_stop = None


def init_decoder(stop):
    global _worker_stop
    _worker_stop = stop


def normalize(f, kind, png, thumb):
    from .decoders import decode_tlg

    def tick():
        if _worker_stop is not None:
            check(_worker_stop)

    tick()
    if kind.startswith("EXTIMG:"):
        from .loader import MANAGER

        image = MANAGER.decode_custom_image(f, kind, _worker_stop or Event())
    else:
        with f.open("rb") as src:
            if kind.startswith("TLG"):
                image = decode_tlg(src, tick=tick)
            else:
                with Image.open(src) as im:
                    validate_size(im.size)
                    image = (
                        ImageOps.exif_transpose(im).convert("RGBA")
                        if kind == "JPEG"
                        else im.convert("RGBA")
                    )
    tick()
    size = image.size
    png.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=png.parent) as tmp:
        work = Path(tmp)
        image.save(work / "rgba.png", compress_level=2)
        box = image.getchannel("A").getbbox()
        if box:
            image = image.crop(box)
        image.thumbnail((224, 224), Image.Resampling.LANCZOS)
        image.save(work / "thumb.png")
        tick()
        os.replace(work / "rgba.png", png)
        os.replace(work / "thumb.png", thumb)
    return Asset(f, png, size, thumb)

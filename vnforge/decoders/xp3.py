"""Pure-Python KiriKiri XP3 archive probing and unencrypted direct extraction."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import struct
import zlib

from ..media import check, sniff

XP3_MAGIC = b"XP3\r\n \n\x1a\x8bg\x01"
PROTECTED_FLAG = 0x80000000


@dataclass(frozen=True)
class Xp3Segment:
    compressed: bool
    start: int
    orig_size: int
    arc_size: int


@dataclass(frozen=True)
class Xp3Entry:
    name: str
    flags: int
    orig_size: int
    adler: int
    segments: tuple[Xp3Segment, ...]


def _safe_relpath(raw_name: str) -> Path | None:
    if not raw_name or "$$$" in raw_name or raw_name.startswith("Warning:"):
        return None
    cleaned = raw_name.replace("\\", "/").lstrip("/")
    parts = []
    for part in PurePosixPath(cleaned).parts:
        if part in ("", ".", ".."):
            continue
        safe = "".join("_" if c in '<>:"|?*\x00' or ord(c) < 32 else c for c in part).strip(" .")
        if safe:
            parts.append(safe)
    if not parts or len(parts[-1]) > 200:
        return None
    return Path(*parts)


def read_xp3_index(path: Path) -> tuple[str, list[Xp3Entry]]:
    """Return ('hxv4' | 'encrypted' | 'plain', entries)."""
    file_size = path.stat().st_size
    with path.open("rb") as f:
        if f.read(11) != XP3_MAGIC:
            raise ValueError("不是有效的 XP3 封包")
        pos = int.from_bytes(f.read(8), "little")
        if not 19 <= pos < file_size:
            return "encrypted", []
        f.seek(pos)
        flag = f.read(1)
        if flag == b"\x80":
            f.read(8)
            pos = int.from_bytes(f.read(8), "little")
            if not 19 <= pos < file_size:
                return "encrypted", []
            f.seek(pos)
            flag = f.read(1)
        if flag == b"\x01":
            zsize = int.from_bytes(f.read(8), "little")
            rsize = int.from_bytes(f.read(8), "little")
            if zsize <= 0 or rsize <= 0 or rsize > 256 * 1024 * 1024 or pos + 17 + zsize > file_size:
                return "encrypted", []
            raw_idx = f.read(zsize)
            try:
                idx = zlib.decompress(raw_idx)
            except zlib.error:
                return "encrypted", []
        elif flag == b"\x00":
            rsize = int.from_bytes(f.read(8), "little")
            if rsize <= 0 or rsize > 256 * 1024 * 1024 or pos + 9 + rsize > file_size:
                return "encrypted", []
            idx = f.read(rsize)
        else:
            return "encrypted", []

        if idx.startswith((b"Hxv4", b"HXv4", b"hxv4")):
            return "hxv4", []

        hnfn: dict[int, str] = {}
        raw_files: list[tuple[str, int, int, int, list[Xp3Segment]]] = []
        off = 0
        parsed_any = False
        while off + 12 <= len(idx):
            tag = idx[off : off + 4]
            sz = struct.unpack_from("<Q", idx, off + 4)[0]
            if sz > len(idx) - off - 12:
                break
            body = memoryview(idx)[off + 12 : off + 12 + sz]
            off += 12 + sz
            if tag in (b"hnfn", b"eliF"):
                if len(body) >= 6:
                    hval, nlen = struct.unpack_from("<IH", body, 0)
                    if 6 + nlen * 2 <= len(body):
                        hnfn[hval] = bytes(body[6 : 6 + nlen * 2]).decode("utf-16-le", "replace")
                        parsed_any = True
            elif tag == b"File":
                parsed_any = True
                sub = 0
                name = ""
                flags = 0
                osize = 0
                adler = 0
                segs: list[Xp3Segment] = []
                while sub + 12 <= len(body):
                    stag = bytes(body[sub : sub + 4])
                    ssz = struct.unpack_from("<Q", body, sub + 4)[0]
                    if ssz > len(body) - sub - 12:
                        break
                    sbody = body[sub + 12 : sub + 12 + ssz]
                    sub += 12 + ssz
                    if stag == b"info" and len(sbody) >= 22:
                        flags, osize, _, nlen = struct.unpack_from("<IQQH", sbody, 0)
                        if 22 + nlen * 2 <= len(sbody):
                            name = bytes(sbody[22 : 22 + nlen * 2]).decode("utf-16-le", "replace")
                    elif stag == b"adlr" and len(sbody) >= 4:
                        adler = struct.unpack_from("<I", sbody, 0)[0]
                    elif stag == b"segm" and len(sbody) >= 28:
                        for s_off in range(0, len(sbody) - (len(sbody) % 28), 28):
                            sflags, start, seg_osize, seg_asize = struct.unpack_from("<IQQQ", sbody, s_off)
                            segs.append(
                                Xp3Segment(
                                    compressed=(sflags & 7) == 1,
                                    start=start,
                                    orig_size=seg_osize,
                                    arc_size=seg_asize,
                                )
                            )
                if segs:
                    raw_files.append((name, flags, osize, adler, segs))

        if not parsed_any or not raw_files:
            return "encrypted", []

        entries: list[Xp3Entry] = []
        protected_count = 0
        for name, flags, osize, adler, segs in raw_files:
            resolved_name = hnfn.get(adler, name)
            if flags & PROTECTED_FLAG:
                protected_count += 1
            entries.append(Xp3Entry(resolved_name, flags, osize, adler, tuple(segs)))

        if protected_count:
            return "encrypted", entries

        # Verify actual payload magic on a few image/table candidates to catch silent XOR filters
        checked = 0
        valid_magic = 0
        for entry in entries:
            rel = _safe_relpath(entry.name)
            if rel is None or not entry.segments:
                continue
            ext = rel.suffix.lower()
            if ext not in {".tlg", ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".txt", ".csv", ".tjs", ".ks"}:
                continue
            seg = entry.segments[0]
            if seg.start + seg.arc_size > file_size or seg.arc_size == 0:
                continue
            f.seek(seg.start)
            chunk = f.read(min(seg.arc_size, 4096))
            try:
                sample = (
                    zlib.decompressobj().decompress(chunk, 512)
                    if seg.compressed
                    else chunk[:512]
                )
            except zlib.error:
                return "encrypted", entries
            checked += 1
            if sniff(sample) != "UNKNOWN":
                valid_magic += 1
            if checked >= 6:
                break

        if checked > 0 and valid_magic == 0:
            return "encrypted", entries
        return "plain", entries


def extract_plain_xp3(archive: Path, out_dir: Path, stop, progress) -> set[Path]:
    state, entries = read_xp3_index(archive)
    if state != "plain":
        raise ValueError("该 XP3 封包带有加密保护，不能按明文封包直接拆解")
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    written: set[Path] = set()
    usable = [e for e in entries if _safe_relpath(e.name) is not None]
    total = len(usable)
    with archive.open("rb") as src:
        for idx, entry in enumerate(usable, 1):
            check(stop)
            rel = _safe_relpath(entry.name)
            if rel is None:
                continue
            target = (out_dir / rel).resolve()
            if not target.is_relative_to(out_dir):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("wb") as dst:
                for seg in entry.segments:
                    check(stop)
                    src.seek(seg.start)
                    if seg.compressed:
                        dec = zlib.decompressobj()
                        rem = seg.arc_size
                        while rem > 0:
                            check(stop)
                            buf = src.read(min(rem, 256 * 1024))
                            if not buf:
                                raise ValueError(f"XP3 数据段截断：{entry.name}")
                            rem -= len(buf)
                            dst.write(dec.decompress(buf))
                        dst.write(dec.flush())
                    else:
                        rem = seg.arc_size
                        while rem > 0:
                            check(stop)
                            buf = src.read(min(rem, 256 * 1024))
                            if not buf:
                                raise ValueError(f"XP3 数据段截断：{entry.name}")
                            rem -= len(buf)
                            dst.write(buf)
            written.add(target)
            if idx == 1 or idx == total or idx % 24 == 0:
                progress(idx, total, "正在直解标准 XP3 封包")
    return written

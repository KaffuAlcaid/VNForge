"""Pure-Python decoder for Softpal PAC archives with GE base images and PGD3 XOR delta patches."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
from struct import unpack, unpack_from

import numpy as np
from PIL import Image

from ..catalog import Layer, Sheet
from ..media import check, validate_size

PAC_MAGIC = b"PAC "
NON_ART_PAC_STEMS = {
    "bgm",
    "bgv",
    "bk",
    "data",
    "em",
    "etc",
    "face",
    "mask",
    "movie",
    "se",
    "system",
    "voice",
}


def is_softpal_pac(path: Path) -> bool:
    if path.suffix.lower() != ".pac":
        return False
    try:
        file_size = path.stat().st_size
        if file_size < 0x804 + 40:
            return False
        with path.open("rb") as f:
            head = f.read(12)
    except OSError:
        return False
    if len(head) < 12 or head[:4] != PAC_MAGIC:
        return False
    zero, count = unpack_from("<II", head, 4)
    return zero == 0 and 0 < count <= 250000 and 0x804 + count * 40 <= file_size


def select_pac_containers(pacs: list[Path], asset_mode: str) -> tuple[Path, ...]:
    by_stem = {p.stem.lower(): p for p in pacs}
    if asset_mode == "cg":
        chosen = [by_stem[k] for k in ("ev", "hcg", "cg", "sd") if k in by_stem]
        if chosen:
            return tuple(chosen)
    else:
        chosen = [by_stem[k] for k in ("st", "stand", "chr", "chara") if k in by_stem]
        if chosen:
            return tuple(chosen)
    return tuple(p for p in pacs if p.stem.lower() not in NON_ART_PAC_STEMS)


@dataclass(frozen=True)
class GeHeader:
    archive: Path
    stamp: int
    name: str
    offset: int
    size: int
    ox: int
    oy: int
    width: int
    height: int
    canvas_w: int
    canvas_h: int
    method: int
    uncomp_len: int
    pack_len: int


@dataclass(frozen=True)
class PgdDiffHeader:
    archive: Path
    stamp: int
    name: str
    offset: int
    size: int
    ox: int
    oy: int
    width: int
    height: int
    bpp: int
    base_name: str
    uncomp_len: int
    pack_len: int


def read_pac_catalog(path: Path, stop=None) -> tuple[list[GeHeader], list[PgdDiffHeader]]:
    stamp = path.stat().st_mtime_ns
    file_size = path.stat().st_size
    with path.open("rb") as f:
        hdr = f.read(12)
        if len(hdr) < 12 or hdr[:4] != PAC_MAGIC:
            raise ValueError("不是有效的 Softpal PAC 封包")
        zero, count = unpack("<II", hdr[4:12])
        if zero != 0 or count < 1 or 0x804 + count * 40 > file_size:
            raise ValueError("PAC 索引头无效")
        f.seek(0x804)
        idx_buf = f.read(count * 40)

        bases: list[GeHeader] = []
        diffs: list[PgdDiffHeader] = []
        for i in range(count):
            if i % 256 == 0 and stop is not None:
                check(stop)
            rec = idx_buf[i * 40 : (i + 1) * 40]
            name = rec[:32].split(b"\x00", 1)[0].decode("cp932", "replace").strip()
            sz, off = unpack_from("<II", rec, 32)
            if not name or sz < 40 or off + sz > file_size:
                continue
            f.seek(off)
            head = f.read(min(56, sz))
            if head[:2] == b"GE" and len(head) >= 40:
                hdr_sz = unpack_from("<H", head, 2)[0]
                if hdr_sz != 32:
                    continue
                ox, oy, w, h, cw, ch = unpack_from("<6i", head, 4)
                method = unpack_from("<H", head, 28)[0]
                ulen, plen = unpack_from("<II", head, 32)
                if w > 0 and h > 0 and cw > 0 and ch > 0 and 40 + plen <= sz:
                    validate_size((cw, ch))
                    bases.append(
                        GeHeader(path, stamp, name, off, sz, ox, oy, w, h, cw, ch, method, ulen, plen)
                    )
            elif head[:4] in (b"PGD3", b"PGD2") and len(head) >= 56:
                pox, poy, pw, ph, pbpp = unpack_from("<5H", head, 4)
                base_ref = head[14:46].split(b"\x00", 1)[0].decode("cp932", "replace").strip()
                ulen, plen = unpack_from("<II", head, 48)
                if pw > 0 and ph > 0 and pbpp in (24, 32) and base_ref and 56 + plen <= sz:
                    diffs.append(
                        PgdDiffHeader(
                            path, stamp, name, off, sz, pox, poy, pw, ph, pbpp, base_ref, ulen, plen
                        )
                    )
    return bases, diffs


def pgd_lz_unpack(src: bytes, uncomp_len: int) -> bytearray:
    dst = bytearray(uncomp_len)
    sp = 0
    dp = 0
    slen = len(src)
    ctl = 0
    bits = 0
    while dp < uncomp_len and sp < slen:
        if bits == 0:
            ctl = src[sp]
            sp += 1
            bits = 8
        if ctl & 1:
            if sp + 2 > slen:
                break
            word = src[sp] | (src[sp + 1] << 8)
            sp += 2
            offset = word >> 4
            if word & 8:
                count = (word & 7) + 4
            else:
                if sp >= slen:
                    break
                count = (((word & 7) << 8) | src[sp]) + 4
                sp += 1
            if offset <= 0 or dp < offset:
                raise ValueError("PGD LZ 回溯偏移无效")
            if dp + count > uncomp_len:
                count = uncomp_len - dp
            start = dp - offset
            if offset >= count:
                dst[dp : dp + count] = dst[start : start + count]
                dp += count
            else:
                for _ in range(count):
                    dst[dp] = dst[start]
                    dp += 1
                    start += 1
        else:
            count = src[sp]
            sp += 1
            if dp + count > uncomp_len:
                count = uncomp_len - dp
            dst[dp : dp + count] = src[sp : sp + count]
            sp += count
            dp += count
        ctl >>= 1
        bits -= 1
    return dst


def _unfilter_method3(buf: memoryview, w: int, h: int, channels: int) -> np.ndarray:
    """Reconstruct BGRA/BGR array from Softpal method-3 scanlines (filters 1, 2, 4)."""
    expected = h + h * w * channels
    if len(buf) < expected:
        raise ValueError("PGD 扫描线数据长度不足")
    flts = buf[:h]
    row_bytes = w * channels
    pix = np.frombuffer(buf[h:expected], dtype=np.uint8).reshape((h, row_bytes))
    out = np.empty_like(pix)

    for y in range(h):
        flt = flts[y]
        data = pix[y]
        if flt == 1:
            cur = np.empty(row_bytes, dtype=np.uint8)
            for c in range(channels):
                d = data[c::channels].astype(np.int32)
                vals = d[0]
                if len(d) > 1:
                    seq = np.empty_like(d)
                    seq[0] = vals
                    seq[1:] = vals - np.cumsum(d[1:])
                    cur[c::channels] = seq & 0xFF
                else:
                    cur[c::channels] = vals & 0xFF
            out[y] = cur
        elif flt == 2:
            if y > 0:
                out[y] = (out[y - 1].astype(np.int16) - data.astype(np.int16)) & 0xFF
            else:
                out[y] = data
        else:
            # Filter 4 (or 0): average of left neighbor in current row and upper neighbor
            if y > 0:
                up = out[y - 1].tolist()
                dl = data.tolist()
                cur_b = bytearray(row_bytes)
                for c in range(channels):
                    cur_b[c] = dl[c]
                for x in range(channels, row_bytes):
                    pred = (cur_b[x - channels] + up[x]) >> 1
                    cur_b[x] = (pred - dl[x]) & 0xFF
                out[y] = np.frombuffer(cur_b, dtype=np.uint8)
            else:
                # Top row fallback
                cur = np.empty(row_bytes, dtype=np.uint8)
                cur[:channels] = data[:channels]
                for c in range(channels):
                    d = data[c::channels].astype(np.int32)
                    if len(d) > 1:
                        seq = np.empty_like(d)
                        seq[0] = d[0]
                        seq[1:] = ((d[0] >> 1) - np.cumsum(d[1:]))
                        cur[c::channels] = seq & 0xFF
                    else:
                        cur[c::channels] = d[0] & 0xFF
                out[y] = cur

    return out.reshape((h, w, channels))


@lru_cache(maxsize=16)
def _decode_ge_bgra(
    archive: Path, stamp: int, offset: int, pack_len: int, uncomp_len: int, method: int
) -> np.ndarray:
    """Return raw (H, W, C) uint8 BGR/BGRA numpy array for a GE base image."""
    if archive.stat().st_mtime_ns != stamp:
        raise ValueError("封包已变更，请重新打开游戏")
    with archive.open("rb") as f:
        f.seek(offset + 40)
        comp = f.read(pack_len)
    dec = pgd_lz_unpack(comp, uncomp_len)
    if method == 3:
        _unk, bpp, w, h = unpack_from("<4H", dec, 0)
        chans = bpp // 8
        arr = _unfilter_method3(memoryview(dec)[8:], w, h, chans)
        arr.setflags(write=False)
        return arr
    raise ValueError(f"暂不支持的 GE 压缩类型：{method}")


def _bgra_to_rgba_image(arr: np.ndarray) -> Image.Image:
    if arr.shape[2] == 4:
        rgba = np.ascontiguousarray(arr[..., [2, 1, 0, 3]])
        return Image.fromarray(rgba, "RGBA")
    rgb = np.ascontiguousarray(arr[..., [2, 1, 0]])
    return Image.fromarray(rgb, "RGB").convert("RGBA")


@dataclass(frozen=True)
class GeBaseAsset:
    hdr: GeHeader
    label_path: Path
    crop_rect: tuple[int, int, int, int] | None = None

    @property
    def size(self) -> tuple[int, int]:
        if self.crop_rect is not None:
            x1, y1, x2, y2 = self.crop_rect
            return (x2 - x1, y2 - y1)
        return (self.hdr.width, self.hdr.height)

    @property
    def source(self) -> Path:
        return self.label_path

    @property
    def thumb(self) -> Path:
        return self.label_path

    def open_image(self) -> Image.Image:
        bgra = _decode_ge_bgra(
            self.hdr.archive,
            self.hdr.stamp,
            self.hdr.offset,
            self.hdr.pack_len,
            self.hdr.uncomp_len,
            self.hdr.method,
        )
        if self.crop_rect is not None:
            x1, y1, x2, y2 = self.crop_rect
            bgra = bgra[y1:y2, x1:x2]
        return _bgra_to_rgba_image(bgra)

    def open_thumb(self) -> Image.Image:
        im = self.open_image()
        box = im.getchannel("A").getbbox()
        if box and box != (0, 0, *im.size):
            im = im.crop(box)
        im.thumbnail((224, 224), Image.Resampling.LANCZOS)
        return im


@dataclass(frozen=True)
class PgdDiffAsset:
    base_hdr: GeHeader
    diff_hdr: PgdDiffHeader
    label_path: Path

    @property
    def size(self) -> tuple[int, int]:
        return (self.diff_hdr.width, self.diff_hdr.height)

    @property
    def source(self) -> Path:
        return self.label_path

    @property
    def thumb(self) -> Path:
        return self.label_path

    def open_image(self) -> Image.Image:
        if self.diff_hdr.archive.stat().st_mtime_ns != self.diff_hdr.stamp:
            raise ValueError("封包已变更，请重新打开游戏")
        base_bgra = _decode_ge_bgra(
            self.base_hdr.archive,
            self.base_hdr.stamp,
            self.base_hdr.offset,
            self.base_hdr.pack_len,
            self.base_hdr.uncomp_len,
            self.base_hdr.method,
        )
        with self.diff_hdr.archive.open("rb") as f:
            f.seek(self.diff_hdr.offset + 56)
            comp = f.read(self.diff_hdr.pack_len)
        dec = pgd_lz_unpack(comp, self.diff_hdr.uncomp_len)
        chans = self.diff_hdr.bpp // 8
        delta = _unfilter_method3(memoryview(dec), self.diff_hdr.width, self.diff_hdr.height, chans)

        x1, y1 = self.diff_hdr.ox, self.diff_hdr.oy
        x2, y2 = x1 + self.diff_hdr.width, y1 + self.diff_hdr.height
        base_crop = base_bgra[y1:y2, x1:x2, :chans]
        patched = base_crop ^ delta
        if base_bgra.shape[2] == 4 and chans == 3:
            alpha = base_bgra[y1:y2, x1:x2, 3:4]
            patched = np.concatenate((patched, alpha), axis=2)
        return _bgra_to_rgba_image(patched)

    def open_thumb(self) -> Image.Image:
        im = self.open_image()
        box = im.getchannel("A").getbbox()
        if box and box != (0, 0, *im.size):
            im = im.crop(box)
        im.thumbnail((224, 224), Image.Resampling.LANCZOS)
        return im


def _sprite_role_and_pose(stem: str) -> tuple[str, str]:
    """Map e.g. 'ST01A_A010' -> ('ST01', 'ST01A_A')."""
    m = re.match(r"^(ST\d+)([A-Z]*_[A-Z]+)\d*$", stem, re.I)
    if m:
        return m.group(1).upper(), f"{m.group(1).upper()}{m.group(2).upper()}"
    if "_" in stem:
        left, right = stem.split("_", 1)
        m2 = re.match(r"^([A-Za-z]+\d+)", left)
        role = m2.group(1).upper() if m2 else left.upper()
        pose = re.sub(r"\d+$", "", f"{left}_{right}").rstrip("_") or stem
        return role, pose
    m3 = re.match(r"^([A-Za-z]+\d+)", stem)
    return (m3.group(1).upper() if m3 else "角色"), stem


def _cg_role_and_scene(arc_stem: str, stem: str) -> tuple[str, str]:
    if arc_stem.lower() == "sd" or stem.upper().startswith("SD"):
        m = re.match(r"^(SD\d+)", stem, re.I)
        return "SD 事件 CG", (m.group(1).upper() if m else stem)
    m = re.match(r"^(EV\d+)", stem, re.I)
    if m:
        num_str = m.group(1)[2:]
        series = f"EV {num_str[0]}xx" if len(num_str) >= 3 else "EV 事件 CG"
        return series, stem
    return arc_stem.upper(), stem


def library(job, stop, log, progress) -> list[Sheet]:
    containers = [Path(p) for p in job.containers if Path(p).is_file()]
    if not containers:
        raise ValueError("未找到可用的 Softpal PAC 封包")

    cg_mode = getattr(job, "asset_mode", "sprite") == "cg"
    sheets: list[Sheet] = []

    for arc in containers:
        check(stop)
        progress(0, len(containers), f"扫描 PAC 索引：{arc.name}")
        bases, diffs = read_pac_catalog(arc, stop)
        if not bases:
            continue

        base_map = {b.name.upper(): b for b in bases}
        diffs_by_base: dict[str, list[PgdDiffHeader]] = defaultdict(list)
        orphan_diffs = 0
        for d in diffs:
            bkey = d.base_name.upper()
            b = base_map.get(bkey)
            if b is None:
                orphan_diffs += 1
                continue
            if d.ox + d.width <= b.width and d.oy + d.height <= b.height:
                diffs_by_base[bkey].append(d)

        if orphan_diffs:
            log("warn", f"{arc.name}：有 {orphan_diffs} 个差分未找到对应底图")

        vroot = arc.parent / arc.stem
        standalone_cg_groups: dict[tuple[str, str, tuple[int, int]], list[GeHeader]] = defaultdict(list)

        total = len(bases)
        for idx, base in enumerate(sorted(bases, key=lambda b: b.name.upper()), 1):
            check(stop)
            progress(idx, total, f"构建 PGD 画布：{base.name}")
            bkey = base.name.upper()
            child_diffs = sorted(diffs_by_base.get(bkey, ()), key=lambda d: d.name.upper())
            base_stem = Path(base.name).stem

            if cg_mode and not child_diffs:
                cat, scene_prefix = _cg_role_and_scene(arc.stem, base_stem)
                # Group standalone multi-variant CG bases (e.g. SD002A, SD002B, SD002C)
                m_grp = re.match(r"^([A-Za-z]+\d+)", base_stem)
                grp_name = m_grp.group(1).upper() if m_grp else scene_prefix
                standalone_cg_groups[(cat, grp_name, (base.canvas_w, base.canvas_h))].append(base)
                continue

            if cg_mode:
                role_label, sheet_name = _cg_role_and_scene(arc.stem, base_stem)
                base_grp = ("CG 底图",)
                diff_grp = ("差分",)
            else:
                role_label, sheet_name = _sprite_role_and_pose(base_stem)
                base_grp = ("素体底图",)
                diff_grp = ("表情",)

            layers: list[Layer] = [
                Layer(
                    asset=GeBaseAsset(base, vroot / base.name),
                    name=base_stem,
                    group=base_grp,
                    x=base.ox,
                    y=base.oy,
                    opacity=255,
                    rank=0,
                    match="精确",
                    visible=True,
                )
            ]

            if child_diffs:
                d0 = child_diffs[0]
                default_crop = (d0.ox, d0.oy, d0.ox + d0.width, d0.oy + d0.height)
                layers.append(
                    Layer(
                        asset=GeBaseAsset(
                            base,
                            vroot / f"{base_stem}__default.png",
                            crop_rect=default_crop,
                        ),
                        name=f"{base_stem} (默认)",
                        group=diff_grp,
                        x=base.ox + d0.ox,
                        y=base.oy + d0.oy,
                        opacity=255,
                        rank=1,
                        match="精确",
                        visible=True,
                    )
                )
                for rank, d in enumerate(child_diffs, 2):
                    d_stem = Path(d.name).stem
                    layers.append(
                        Layer(
                            asset=PgdDiffAsset(base, d, vroot / d.name),
                            name=d_stem,
                            group=diff_grp,
                            x=base.ox + d.ox,
                            y=base.oy + d.oy,
                            opacity=255,
                            rank=rank,
                            match="精确",
                            visible=False,
                            replace=True,
                        )
                    )

            sheets.append(
                Sheet(
                    character=role_label,
                    name=sheet_name,
                    size=(base.canvas_w, base.canvas_h),
                    layers=layers,
                    source=vroot / base.name,
                )
            )

        for (cat, grp_name, dim), grp_bases in sorted(standalone_cg_groups.items()):
            layers = [
                Layer(
                    asset=GeBaseAsset(b, vroot / b.name),
                    name=Path(b.name).stem,
                    group=("差分",) if len(grp_bases) > 1 else ("原图",),
                    x=b.ox,
                    y=b.oy,
                    opacity=255,
                    rank=rank,
                    match="精确",
                    visible=(rank == 0),
                )
                for rank, b in enumerate(grp_bases)
            ]
            sheets.append(
                Sheet(
                    character=cat,
                    name=grp_name if len(grp_bases) > 1 else Path(grp_bases[0].name).stem,
                    size=dim,
                    layers=layers,
                    source=vroot / grp_bases[0].name,
                )
            )

    if not sheets:
        raise ValueError("未在 PAC 封包中找到受支持的 GE / PGD 图像")
    log("success", f"Softpal PGD 已加载 {len(sheets)} 组画布")
    return sheets

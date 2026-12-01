"""Pure-Python decoder for Kogado HyPack (.pak) archives (e.g. Symphonic Rain EVCG.PAK / EVBG.PAK)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
import os
from pathlib import Path
import re
from struct import unpack_from

from PIL import Image

from ..catalog import Layer, Sheet
from ..media import check, validate_size

HYPACK_MAGIC = b"HyPack"
IMAGE_EXTS = {"png", "bmp", "jpg", "jpeg"}

_COCOTTE_INITFREQ = (
    1400, 640, 320, 240, 160, 120, 80, 64,
    48, 40, 32, 24, 20, 20, 20, 20,
    16, 16, 16, 16, 12, 12, 12, 12,
    12, 12, 8, 8, 8, 8, 8, 8,
    *([6] * 16),
    *([5] * 16),
    *([4] * 32),
    *([3] * 38),
    *([2] * 123),
)


def is_hypack_archive(path: Path) -> bool:
    if path.suffix.lower() != ".pak":
        return False
    try:
        with path.open("rb") as f:
            hdr = f.read(16)
    except OSError:
        return False
    if len(hdr) < 16 or hdr[:6] != HYPACK_MAGIC:
        return False
    _v1, _v2, idx_off, count = unpack_from("<BBII", hdr, 6)
    try:
        file_size = path.stat().st_size
    except OSError:
        return False
    return 0 < count <= 200000 and 16 + idx_off + count * 48 <= file_size


def select_hypack_containers(paks: list[Path], asset_mode: str) -> tuple[Path, ...]:
    by_stem = {p.stem.lower(): p for p in paks}
    if asset_mode == "cg":
        if "evbg" in by_stem:
            return (by_stem["evbg"],)
        ev_like = [p for p in paks if p.stem.lower().startswith(("evbg", "event"))]
        if ev_like:
            return tuple(ev_like)
        if "evcg" in by_stem:
            return (by_stem["evcg"],)
    else:
        if "evcg" in by_stem:
            return (by_stem["evcg"],)
        chr_like = [p for p in paks if p.stem.lower().startswith(("evcg", "chr", "chara", "stand"))]
        if chr_like:
            return tuple(chr_like)
    # Fallback: check which PAK actually contains raster image entries
    img_paks = []
    for p in paks:
        if p.stem.lower() in {"script", "evse", "voice", "bgm", "se", "sound"}:
            continue
        try:
            idx = read_hypack_index(p)
        except (OSError, ValueError):
            continue
        if any(e.ext.lower() in IMAGE_EXTS for e in idx):
            img_paks.append(p)
    return tuple(img_paks)


@dataclass(frozen=True)
class HyPackEntry:
    archive: Path
    stamp: int
    stem: str
    ext: str
    offset: int
    uncomp_size: int
    comp_size: int
    flags: int

    @property
    def filename(self) -> str:
        return f"{self.stem}.{self.ext}" if self.ext else self.stem


def read_hypack_index(path: Path) -> list[HyPackEntry]:
    stamp = path.stat().st_mtime_ns
    file_size = path.stat().st_size
    with path.open("rb") as f:
        hdr = f.read(16)
        if len(hdr) < 16 or hdr[:6] != HYPACK_MAGIC:
            raise ValueError("不是有效的 HyPack 封包")
        _v1, _v2, idx_off, count = unpack_from("<BBII", hdr, 6)
        table_pos = 16 + idx_off
        if count < 1 or table_pos + count * 48 > file_size:
            raise ValueError("HyPack 索引越界")
        f.seek(table_pos)
        buf = f.read(count * 48)

    entries: list[HyPackEntry] = []
    for i in range(count):
        rec = buf[i * 48 : (i + 1) * 48]
        stem = rec[:21].split(b"\x00", 1)[0].decode("cp932", "replace").strip()
        ext = rec[21:24].split(b"\x00", 1)[0].decode("cp932", "replace").strip()
        rel_off, usz, csz, flags = unpack_from("<IIIH", rec, 24)
        abs_off = 16 + rel_off
        if stem and csz > 0 and abs_off + csz <= file_size:
            entries.append(HyPackEntry(path, stamp, stem, ext, abs_off, usz, csz, flags))
    return entries


def cocotte_decompress(data: bytes, max_bytes: int = 0) -> bytes:
    """Pure-Python decoder for Kogado HyPack 0x0102 (QSModel range coder + MTF + BWT)."""
    src_len = len(data)
    pos = 0
    out = bytearray()

    cf = [0] * 258
    cf[257] = 4096
    newf = [0] * 258
    search = [0] * 129
    search[128] = 256

    rescale = 0
    nextleft = 0
    left = 0
    incr = 0

    def do_rescale() -> None:
        nonlocal rescale, nextleft, left, incr
        if nextleft != 0:
            incr += 1
            left = nextleft
            nextleft = 0
            return
        if rescale < 2000:
            rescale <<= 1
            if rescale > 2000:
                rescale = 2000
        c = 4096
        missing = 4096
        for i in range(256, 0, -1):
            tmp = newf[i]
            c -= tmp
            cf[i] = c
            tmp = (tmp >> 1) | 1
            missing -= tmp
            newf[i] = tmp
        tmp0 = (newf[0] >> 1) | 1
        missing -= tmp0
        newf[0] = tmp0
        incr = missing // rescale
        nextleft = missing % rescale
        left = rescale - nextleft
        i = 257
        while i != 0:
            end = (cf[i] - 1) >> 5
            i -= 1
            start = cf[i] >> 5
            for s in range(start, end + 1):
                search[s] = i

    def reset_qsm() -> None:
        nonlocal rescale, nextleft
        rescale = (257 >> 4) | 2
        nextleft = 0
        newf[:257] = _COCOTTE_INITFREQ
        do_rescale()

    reset_qsm()
    mtf = bytearray(range(256))
    bottom = (1 << 31) >> 8

    while pos + 4 < src_len:
        src_blk, dst_blk = unpack_from("<HH", data, pos)
        if src_blk <= 4 or dst_blk == 0 or pos + src_blk > src_len:
            break
        comp_sz = src_blk - 4
        decomp_sz = dst_blk + 2
        chunk = data[pos + 4 : pos + src_blk]
        pos += src_blk

        if comp_sz == decomp_sz:
            buf = bytearray(chunk)
            reset_qsm()
        else:
            if comp_sz < 2:
                break
            buf = bytearray(decomp_sz)
            si = 2
            rc_buf = chunk[1]
            low = rc_buf >> 1
            rng = 1 << 7
            di = 0
            while si < comp_sz:
                while rng <= bottom:
                    low = ((low << 8) | ((rc_buf << 7) & 0xFF)) & 0xFFFFFFFF
                    if si >= comp_sz:
                        break
                    rc_buf = chunk[si]
                    si += 1
                    low |= rc_buf >> 1
                    rng = (rng << 8) & 0xFFFFFFFF
                help_v = rng >> 12
                if not help_v:
                    break
                tmp = low // help_v
                ltf = 4095 if (tmp >> 12) else tmp
                lo = search[ltf >> 5]
                hi = search[(ltf >> 5) + 1] + 1
                while lo + 1 < hi:
                    mid = (lo + hi) >> 1
                    if ltf < cf[mid]:
                        hi = mid
                    else:
                        lo = mid
                ch = lo
                if ch == 256 or di >= decomp_sz:
                    break
                buf[di] = ch
                di += 1
                lt_f = cf[ch]
                sy_f = cf[ch + 1] - lt_f
                tmp2 = help_v * lt_f
                low -= tmp2
                if lt_f + sy_f < 4096:
                    rng = help_v * sy_f
                else:
                    rng -= tmp2
                if left <= 0:
                    do_rescale()
                left -= 1
                newf[ch] += incr

        for i in range(decomp_sz):
            n = buf[i]
            if n:
                c = mtf[n]
                mtf[1 : n + 1] = mtf[0:n]
                mtf[0] = c
                buf[i] = c
            else:
                buf[i] = mtf[0]

        top = buf[0] | (buf[1] << 8)
        if top >= dst_blk:
            break
        bwt = memoryview(buf)[2:decomp_sz]
        counts = [0] * 256
        for b in bwt:
            counts[b] += 1
        s = 0
        cum = [0] * 256
        for i in range(256):
            s += counts[i]
            cum[i] = s
        sort_tbl = [0] * dst_blk
        for i in range(dst_blk - 1, -1, -1):
            b = bwt[i]
            idx = cum[b] - 1
            cum[b] = idx
            sort_tbl[idx] = i
        ptr = sort_tbl[top]
        blk_out = bytearray(dst_blk)
        for i in range(dst_blk):
            blk_out[i] = bwt[ptr]
            ptr = sort_tbl[ptr]
        out.extend(blk_out)
        if max_bytes and len(out) >= max_bytes:
            break

    return bytes(out)


def read_entry_payload(entry: HyPackEntry) -> bytes:
    if entry.archive.stat().st_mtime_ns != entry.stamp:
        raise ValueError("封包已变更，请重新打开游戏")
    with entry.archive.open("rb") as f:
        f.seek(entry.offset)
        raw = f.read(entry.comp_size)
    if entry.flags == 0x0102:
        return cocotte_decompress(raw)
    if entry.flags == 0x0100:
        return raw
    raise ValueError(f"暂不支持的 HyPack 压缩标记：0x{entry.flags:04x}")


def _probe_entry_size(entry: HyPackEntry, cached_png: Path | None = None) -> tuple[int, int]:
    if cached_png is not None and cached_png.is_file():
        try:
            with Image.open(cached_png) as im:
                validate_size(im.size)
                return im.size
        except OSError:
            cached_png.unlink(missing_ok=True)
    if entry.flags == 0x0100:
        im = _load_uncompressed_rgba(entry.archive, entry.stamp, entry.offset, entry.comp_size)
        validate_size(im.size)
        return im.size
    if entry.flags == 0x0102:
        with entry.archive.open("rb") as f:
            f.seek(entry.offset)
            # First Cocotte block is at most 64 KiB compressed and yields 8 KiB uncompressed header
            raw_head = f.read(min(entry.comp_size, 65540))
        head = cocotte_decompress(raw_head, max_bytes=512)
        if len(head) >= 26 and head[:2] == b"BM":
            w, h = unpack_from("<ii", head, 18)
            dim = (abs(w), abs(h))
            validate_size(dim)
            return dim
        if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = unpack_from(">II", head, 16)
            validate_size((w, h))
            return (w, h)
        full = read_entry_payload(entry)
        with Image.open(BytesIO(full)) as im:
            validate_size(im.size)
            return im.size
    raise ValueError(f"暂不支持的 HyPack 压缩标记：0x{entry.flags:04x}")


def _decode_and_cache_png(entry: HyPackEntry, dst_png: Path) -> Image.Image:
    if dst_png.is_file():
        try:
            with Image.open(dst_png) as im:
                return im.convert("RGBA")
        except OSError:
            dst_png.unlink(missing_ok=True)
    payload = read_entry_payload(entry)
    with Image.open(BytesIO(payload)) as im:
        rgba = im.convert("RGBA")
    validate_size(rgba.size)
    dst_png.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst_png.with_name(f".tmp-{os.getpid()}-{id(entry)}-{dst_png.name}")
    try:
        rgba.save(tmp, "PNG", compress_level=1)
        os.replace(tmp, dst_png)
    except OSError:
        tmp.unlink(missing_ok=True)
    return rgba


@lru_cache(maxsize=64)
def _load_uncompressed_rgba(archive: Path, stamp: int, offset: int, comp_size: int) -> Image.Image:
    if archive.stat().st_mtime_ns != stamp:
        raise ValueError("封包已变更，请重新打开游戏")
    with archive.open("rb") as f:
        f.seek(offset)
        raw = f.read(comp_size)
    with Image.open(BytesIO(raw)) as im:
        return im.convert("RGBA")


@dataclass(frozen=True)
class HyPackAsset:
    label_path: Path
    size: tuple[int, int]
    entry: HyPackEntry | None = None
    cached_png: Path | None = None
    crop_box: tuple[int, int, int, int] | None = None
    alpha_mask_entry: HyPackEntry | None = None
    alpha_mask_box: tuple[int, int, int, int] | None = None

    @property
    def source(self) -> Path:
        return self.label_path

    @property
    def thumb(self) -> Path:
        return self.label_path

    def open_image(self) -> Image.Image:
        if self.cached_png is not None and self.entry is not None:
            out = _decode_and_cache_png(self.entry, self.cached_png)
        elif self.cached_png is not None:
            with Image.open(self.cached_png) as im:
                out = im.convert("RGBA")
        elif self.entry is not None and self.entry.flags == 0x0100:
            out = _load_uncompressed_rgba(
                self.entry.archive,
                self.entry.stamp,
                self.entry.offset,
                self.entry.comp_size,
            ).copy()
        elif self.entry is not None:
            raw = read_entry_payload(self.entry)
            with Image.open(BytesIO(raw)) as im:
                out = im.convert("RGBA")
        else:
            raise ValueError("无效的 HyPack 图像引用")

        if self.crop_box is not None:
            out = out.crop(self.crop_box)
        if self.alpha_mask_entry is not None and self.alpha_mask_box is not None:
            base = _load_uncompressed_rgba(
                self.alpha_mask_entry.archive,
                self.alpha_mask_entry.stamp,
                self.alpha_mask_entry.offset,
                self.alpha_mask_entry.comp_size,
            )
            mask_a = base.crop(self.alpha_mask_box).getchannel("A")
            if mask_a.size == out.size:
                out.putalpha(mask_a)
        return out

    def open_thumb(self) -> Image.Image:
        im = self.open_image()
        box = im.getchannel("A").getbbox()
        if box and box != (0, 0, *im.size):
            im = im.crop(box)
        im.thumbnail((224, 224), Image.Resampling.LANCZOS)
        return im


def _parse_coord_csv(raw: bytes) -> dict[int, tuple[int, int]]:
    out: dict[int, tuple[int, int]] = {}
    for line in raw.decode("cp932", "replace").splitlines():
        cols = [c.strip() for c in line.split(",")]
        if len(cols) >= 4 and cols[0] == "#" and cols[1].isdigit():
            try:
                out[int(cols[1])] = (int(cols[2]), int(cols[3]))
            except ValueError:
                continue
    return out


def _parse_album_csv(raw: bytes) -> list[tuple[int, list[int]]]:
    groups: list[tuple[int, list[int]]] = []
    for line in raw.decode("cp932", "replace").splitlines():
        cols = [c.strip() for c in line.split(",")]
        if len(cols) >= 3 and cols[0] == "#" and cols[1].isdigit():
            ev_idx = int(cols[1])
            nums = [int(c) for c in cols[2:] if c.isdigit() and int(c) > 0]
            if nums:
                groups.append((ev_idx, nums))
    return groups


def _build_sprite_sheets(
    entries: list[HyPackEntry], stop, log, progress
) -> list[Sheet]:
    by_name = {e.filename.lower(): e for e in entries}
    eye_coords: dict[int, tuple[int, int]] = {}
    fea_coords: dict[int, tuple[int, int]] = {}
    if "eyeanime.csv" in by_name:
        eye_coords = _parse_coord_csv(read_entry_payload(by_name["eyeanime.csv"]))
    if "feaanime.csv" in by_name:
        fea_coords = _parse_coord_csv(read_entry_payload(by_name["feaanime.csv"]))

    chr_items: list[tuple[int, HyPackEntry, tuple[int, int]]] = []
    eye_by_num: dict[int, HyPackEntry] = {}
    fea_by_num: dict[int, HyPackEntry] = {}

    for ent in entries:
        low = ent.stem.lower()
        if ent.ext.lower() not in IMAGE_EXTS:
            continue
        m_chr = re.fullmatch(r"([a-z]*chr)(\d+)", low)
        m_eye = re.fullmatch(r"([a-z]*eye)(\d+)", low)
        m_fea = re.fullmatch(r"([a-z]*fea)(\d+)", low)
        if m_eye:
            eye_by_num[int(m_eye.group(2))] = ent
        elif m_fea:
            fea_by_num[int(m_fea.group(2))] = ent
        elif m_chr:
            num = int(m_chr.group(2))
            im = _load_uncompressed_rgba(ent.archive, ent.stamp, ent.offset, ent.comp_size)
            validate_size(im.size)
            box = im.getchannel("A").getbbox()
            # Skip empty or thin date/caption banners (e.g. Symphonic Rain srchr160..215)
            if not box or (box[3] - box[1]) < im.height * 0.20:
                continue
            chr_items.append((num, ent, im.size))

    if not chr_items:
        return []

    chr_items.sort(key=lambda x: x[0])

    # Partition numbered sprites into clean character/outfit runs using decade + canvas geometry + part affinity
    runs: list[list[tuple[int, HyPackEntry, tuple[int, int]]]] = []
    cur_run: list[tuple[int, HyPackEntry, tuple[int, int]]] = []
    for item in chr_items:
        num, _ent, sz = item
        if not cur_run:
            cur_run.append(item)
            continue
        prev_num, _pent, prev_sz = cur_run[-1]
        has_fea = num in fea_coords
        prev_fea = prev_num in fea_coords
        decade_break = (num < 100 or prev_num < 100) and (num // 10 != prev_num // 10)
        if decade_break or sz != prev_sz or has_fea != prev_fea or (num - prev_num > 3):
            runs.append(cur_run)
            cur_run = [item]
        else:
            cur_run.append(item)
    if cur_run:
        runs.append(cur_run)

    sheets: list[Sheet] = []
    total = sum(len(r) for r in runs)
    done = 0
    for run in runs:
        first_num, last_num = run[0][0], run[-1][0]
        role_label = (
            f"角色 {first_num:03d}"
            if first_num == last_num
            else f"角色 {first_num:03d}-{last_num:03d}"
        )
        for num, chr_ent, canvas_sz in run:
            check(stop)
            done += 1
            progress(done, total, f"拼装 HyPack 立绘：{chr_ent.stem}")
            vroot = chr_ent.archive.parent / chr_ent.archive.stem
            layers: list[Layer] = [
                Layer(
                    asset=HyPackAsset(vroot / chr_ent.filename, canvas_sz, entry=chr_ent),
                    name=chr_ent.stem,
                    group=("立绘底图",),
                    x=0,
                    y=0,
                    opacity=255,
                    rank=0,
                    match="精确",
                    visible=True,
                )
            ]
            rank = 1

            # Attach vertical-strip eye blink frames from EyeAnime.csv
            if num in eye_coords and num in eye_by_num:
                ex, ey = eye_coords[num]
                eye_ent = eye_by_num[num]
                eye_im = _load_uncompressed_rgba(
                    eye_ent.archive, eye_ent.stamp, eye_ent.offset, eye_ent.comp_size
                )
                ew, eh_total = eye_im.size
                n_frames = 2 if (eh_total >= ew and eh_total % 2 == 0) else 1
                fh = eh_total // n_frames
                if ex + ew <= canvas_sz[0] and ey + fh <= canvas_sz[1]:
                    mask_rect = (ex, ey, ex + ew, ey + fh)
                    layers.append(
                        Layer(
                            asset=HyPackAsset(
                                vroot / f"{chr_ent.stem}_eye0.png",
                                (ew, fh),
                                entry=chr_ent,
                                crop_box=mask_rect,
                            ),
                            name="睁眼",
                            group=("眼部",),
                            x=ex,
                            y=ey,
                            opacity=255,
                            rank=rank,
                            match="精确",
                            visible=True,
                        )
                    )
                    rank += 1
                    frame_names = ("半闭", "闭眼") if n_frames == 2 else ("眨眼",)
                    for fi in range(n_frames):
                        lbl = frame_names[fi] if fi < len(frame_names) else f"眼部 {fi + 1}"
                        layers.append(
                            Layer(
                                asset=HyPackAsset(
                                    vroot / f"{eye_ent.stem}_{fi + 1}.png",
                                    (ew, fh),
                                    entry=eye_ent,
                                    crop_box=(0, fi * fh, ew, (fi + 1) * fh),
                                    alpha_mask_entry=chr_ent,
                                    alpha_mask_box=mask_rect,
                                ),
                                name=lbl,
                                group=("眼部",),
                                x=ex,
                                y=ey,
                                opacity=255,
                                rank=rank,
                                match="精确",
                                visible=False,
                            )
                        )
                        rank += 1

            # Attach vertical-strip wing/feature animation frames from FeaAnime.csv
            if num in fea_coords and num in fea_by_num:
                fx, fy = fea_coords[num]
                fea_ent = fea_by_num[num]
                fea_im = _load_uncompressed_rgba(
                    fea_ent.archive, fea_ent.stamp, fea_ent.offset, fea_ent.comp_size
                )
                fw, fh_total = fea_im.size
                n_fea = 3 if fh_total % 3 == 0 else (2 if fh_total % 2 == 0 else 1)
                ffh = fh_total // n_fea
                if fx + fw <= canvas_sz[0] and fy + ffh <= canvas_sz[1]:
                    for fi in range(n_fea):
                        layers.append(
                            Layer(
                                asset=HyPackAsset(
                                    vroot / f"{fea_ent.stem}_{fi + 1}.png",
                                    (fw, ffh),
                                    entry=fea_ent,
                                    crop_box=(0, fi * ffh, fw, (fi + 1) * ffh),
                                ),
                                name=f"部件帧 {fi + 1}",
                                group=("动态部件",),
                                x=fx,
                                y=fy,
                                opacity=255,
                                rank=rank,
                                match="精确",
                                visible=(fi == 0),
                            )
                        )
                        rank += 1

            sheets.append(
                Sheet(
                    character=role_label,
                    name=chr_ent.stem,
                    size=canvas_sz,
                    layers=layers,
                    source=vroot / chr_ent.filename,
                )
            )
    return sheets


def _build_cg_sheets(
    containers: list[Path], entries: list[HyPackEntry], job, stop, log, progress
) -> list[Sheet]:
    # Check sibling SR.PAK for official CG gallery table (albumtbl.csv)
    album_groups: list[tuple[int, list[int]]] = []
    for arc in containers:
        sr_pak = next(
            (p for p in arc.parent.iterdir() if p.is_file() and p.name.lower() == "sr.pak"),
            None,
        )
        if sr_pak is not None:
            try:
                for e in read_hypack_index(sr_pak):
                    if e.filename.lower() == "albumtbl.csv":
                        album_groups = _parse_album_csv(read_entry_payload(e))
                        break
            except (OSError, ValueError):
                pass
        if album_groups:
            break

    bg_by_num: dict[int, HyPackEntry] = {}
    generic_imgs: list[HyPackEntry] = []
    for ent in entries:
        if ent.ext.lower() not in IMAGE_EXTS:
            continue
        m = re.fullmatch(r"srbg(\d+)", ent.stem.lower())
        if m:
            bg_by_num[int(m.group(1))] = ent
        elif not ent.stem.lower().startswith("sran"):
            generic_imgs.append(ent)

    # Determine which entries need decoding
    needed_entries: list[HyPackEntry] = []
    if album_groups and bg_by_num:
        seen_nums: set[int] = set()
        for _ev_idx, nums in album_groups:
            for n in nums:
                if n in bg_by_num and n not in seen_nums:
                    seen_nums.add(n)
                    needed_entries.append(bg_by_num[n])
    elif bg_by_num:
        # Fallback if albumtbl.csv is absent: Event CGs in EVBG are numbered >= 500
        ev_nums = [n for n in sorted(bg_by_num) if n >= 500] or sorted(bg_by_num)
        needed_entries = [bg_by_num[n] for n in ev_nums]
    else:
        needed_entries = generic_imgs

    if not needed_entries:
        return []

    hypack_cache = Path(job.cache) / "hypack"
    hypack_cache.mkdir(parents=True, exist_ok=True)

    size_map: dict[tuple[Path, str], tuple[int, int]] = {}
    png_map: dict[tuple[Path, str], Path] = {}

    for idx, ent in enumerate(needed_entries, 1):
        check(stop)
        progress(idx, len(needed_entries), f"探测 HyPack 事件图尺寸：{ent.filename}")
        key = (ent.archive, ent.filename.lower())
        cpath = (
            hypack_cache / f"{ent.archive.stem}_{ent.stamp}_{ent.stem}.png"
            if ent.flags == 0x0102
            else None
        )
        if cpath is not None:
            png_map[key] = cpath
        try:
            size_map[key] = _probe_entry_size(ent, cpath)
        except Exception as e:
            log("warn", f"{ent.filename}：{e}")

    sheets: list[Sheet] = []
    if album_groups and bg_by_num:
        for ev_idx, nums in album_groups:
            valid = [
                bg_by_num[n]
                for n in nums
                if n in bg_by_num and (bg_by_num[n].archive, bg_by_num[n].filename.lower()) in size_map
            ]
            if not valid:
                continue
            first_key = (valid[0].archive, valid[0].filename.lower())
            dim = size_map[first_key]
            scene_name = f"EV {ev_idx + 1:02d}"
            layers: list[Layer] = []
            for rank, ent in enumerate(valid):
                ekey = (ent.archive, ent.filename.lower())
                if size_map.get(ekey) != dim:
                    continue
                vpath = ent.archive.parent / ent.archive.stem / ent.filename
                layers.append(
                    Layer(
                        asset=HyPackAsset(
                            vpath,
                            dim,
                            entry=ent,
                            cached_png=png_map.get(ekey),
                        ),
                        name=ent.stem,
                        group=("差分",),
                        x=0,
                        y=0,
                        opacity=255,
                        rank=rank,
                        match="精确",
                        visible=(rank == 0),
                    )
                )
            if layers:
                sheets.append(
                    Sheet(
                        character="事件 CG",
                        name=scene_name,
                        size=dim,
                        layers=layers,
                        source=valid[0].archive.parent / scene_name,
                    )
                )
    else:
        for ent in needed_entries:
            ekey = (ent.archive, ent.filename.lower())
            if ekey not in size_map:
                continue
            dim = size_map[ekey]
            vpath = ent.archive.parent / ent.archive.stem / ent.filename
            sheets.append(
                Sheet(
                    character=ent.archive.stem.upper(),
                    name=ent.stem,
                    size=dim,
                    layers=[
                        Layer(
                            asset=HyPackAsset(
                                vpath,
                                dim,
                                entry=None if ekey in png_map else ent,
                                cached_png=png_map.get(ekey),
                            ),
                            name=ent.stem,
                            group=("原图",),
                            x=0,
                            y=0,
                            opacity=255,
                            rank=0,
                            match="原图",
                            visible=True,
                        )
                    ],
                    source=vpath,
                )
            )
    return sheets


def library(job, stop, log, progress) -> list[Sheet]:
    containers = [Path(p) for p in job.containers if Path(p).is_file()]
    if not containers:
        raise ValueError("未找到可用的 HyPack 封包")

    cg_mode = getattr(job, "asset_mode", "sprite") == "cg"
    all_entries: list[HyPackEntry] = []
    for arc in containers:
        check(stop)
        progress(0, len(containers), f"读取 HyPack 索引：{arc.name}")
        all_entries.extend(read_hypack_index(arc))

    if not cg_mode:
        sheets = _build_sprite_sheets(all_entries, stop, log, progress)
        if not sheets:
            sheets = _build_cg_sheets(containers, all_entries, job, stop, log, progress)
    else:
        sheets = _build_cg_sheets(containers, all_entries, job, stop, log, progress)

    if not sheets:
        raise ValueError("未在 HyPack 封包中找到受支持的立绘或事件图")
    log("success", f"Kogado HyPack 已加载 {len(sheets)} 组画布")
    return sheets

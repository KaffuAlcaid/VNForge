"""Circus CRXB index and CRXG/CRXD images. Coordinates are in the original game canvas."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from struct import Struct, unpack_from
import zlib
import numpy as np
from PIL import Image

from ..catalog import Layer, Sheet
from ..media import check, validate_size

_HEADER = Struct("<4shhHHHHhH")
_INDEX = Struct("<II24s")


@dataclass(frozen=True)
class Block:
    path: Path
    stamp: int
    offset: int
    length: int
    rect: tuple[int, int, int, int]


def geometry(header):
    if len(header) < 20 or header[:4] != b"CRXG":
        raise ValueError("立绘图像头不完整")
    _, x, y, w, h, compression, flags, depth, mode = _HEADER.unpack_from(header)
    validate_size((w, h))
    if compression not in (2, 3) or depth not in (0, 1) or mode not in (0, 1, 2):
        raise ValueError("暂不支持这个 CRX 图像版本")
    return x, y, x + w, y + h


@lru_cache(maxsize=6)
def pixels(block):
    # Treat cached arrays as immutable; a differential entry may share its base
    # and its correction block with many other outfits.
    if block.path.stat().st_mtime_ns != block.stamp:
        raise ValueError("游戏资源已变更，请重新打开游戏")
    with block.path.open("rb") as f:
        f.seek(block.offset)
        data = f.read(block.length)
    rect = geometry(data)
    _, _, _, w, h, comp, flags, depth, mode = _HEADER.unpack_from(data)
    if rect != block.rect:
        raise ValueError("图像索引与图像头不一致")
    channels = 3 if depth == 0 else 4
    pos = 20
    if comp == 3:
        pos += 4 + 16 * unpack_from("<I", data, pos)[0]
    if flags & 16:
        pos += 4
    if pos >= len(data):
        raise ValueError("图像数据不完整")
    bound = h * (w * channels * 2 + 1)
    dec = zlib.decompressobj()
    raw = dec.decompress(memoryview(data)[pos:], bound + 1)
    if not dec.eof or len(raw) > bound:
        raise ValueError("压缩图层不完整或超过声明尺寸")
    buf = memoryview(raw)
    p = 0
    rows = np.empty((h, w, channels), np.uint8)
    for y, row in enumerate(rows):
        if p >= len(raw):
            raise ValueError("缺少图像行")
        typ = raw[p]
        p += 1
        if typ == 4:
            for channel in range(channels):
                x = 0
                while x < w:
                    v = raw[p]
                    p += 1
                    count = 1
                    if x + 1 < w and raw[p] == v:
                        count += raw[p + 1]
                        p += 2
                    if x + count > w:
                        raise ValueError("图像游程超出行宽")
                    row[x : x + count, channel] = v
                    x += count
            continue
        if typ > 3 or (y == 0 and typ != 0):
            raise ValueError("无效的 CRX 行预测")
        n = w * channels
        row[:] = np.frombuffer(buf[p : p + n], np.uint8).reshape(w, channels)
        p += n
        if typ == 0:
            np.add.accumulate(row, axis=0, dtype=np.uint8, out=row)
        elif typ == 1:
            row += rows[y - 1]
        elif typ == 2:
            row[1:] += rows[y - 1, :-1]
        else:
            row[:-1] += rows[y - 1, 1:]
    if p != len(raw):
        raise ValueError("CRX 行数据长度不符")
    rgba = np.empty((h, w, 4), np.uint8)
    if channels == 3 or mode == 1:
        rgba[:, :, :3] = rows[:, :, 2::-1]
        rgba[:, :, 3] = 255 if channels == 3 else rows[:, :, 3]
    else:
        rgba[:, :, :3] = rows[:, :, 3:0:-1]
        rgba[:, :, 3] = rows[:, :, 0] ^ (255 if mode == 0 else 0)
    rgba.flags.writeable = False
    return rgba


def intersect(a, b):
    r = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    return r if r[0] < r[2] and r[1] < r[3] else None


def region(r, origin):
    return np.s_[
        r[1] - origin[1] : r[3] - origin[1], r[0] - origin[0] : r[2] - origin[0]
    ]


@dataclass(frozen=True)
class CircusAsset:
    source: Path
    base: Block
    box: tuple | None
    variant: bool = False
    delta: Block | None = None

    @property
    def size(self):
        x, y, r, b = self.box if self.variant else self.base.rect
        return r - x, b - y

    @property
    def thumb(self):
        return self.source

    def open_image(self):
        base = pixels(self.base)
        if not self.variant:
            if self.box:
                base = base.copy()
                base[region(self.box, self.base.rect)] = 0
            return Image.fromarray(base)
        out = base[region(self.box, self.base.rect)].copy()
        if self.delta and (r := intersect(self.box, self.delta.rect)):
            dst = out[region(r, self.box)]
            diff = pixels(self.delta)[region(r, self.delta.rect)]
            dst[:, :, :3] += diff[:, :, :3]
            dst[:, :, 3] -= diff[:, :, 3]
        return Image.fromarray(out)

    def open_thumb(self):
        im = self.open_image()
        box = im.getchannel("A").getbbox()
        if box:
            im = im.crop(box)
        im.thumbnail((224, 224), Image.Resampling.LANCZOS)
        return im


def index_file(path, stop):
    st = path.stat()

    def block(off, length, header):
        if not 20 <= length <= 256 * 1024**2:
            raise ValueError("无效的 CRX 图像长度")
        return Block(path, st.st_mtime_ns, off, length, geometry(header))

    with path.open("rb") as f:
        first = f.read(64)
        if first[:4] == b"CRXG":
            b = block(0, st.st_size, first)
            a = CircusAsset(path, b, None)
            x, y, r, t = b.rect
            size = max(a.size[0], r), max(a.size[1], t)
            validate_size(size)
            return [
                Sheet(
                    "独立插图",
                    path.stem,
                    size,
                    [Layer(a, path.stem, ("原图",), x, y, 255, 0, "原图")],
                    path,
                )
            ]
        if first[:4] != b"CRXB" or len(first) < 16:
            raise ValueError("未识别的立绘包")
        count, w, h = unpack_from("<IHH", first, 8)
        validate_size((w, h))
        if not 0 < count <= 50000 or 16 + count * 32 > st.st_size:
            raise ValueError("无效的立绘目录")
        f.seek(16)
        entries = list(_INDEX.iter_unpack(f.read(count * 32)))
        names = {
            off: name.split(b"\0")[0]
            .decode("cp932", "replace")
            .replace("\\", "/")
            .rsplit("/", 1)[-1]
            for off, _, name in entries
        }
        offsets = sorted(names)
        ends = dict(zip(offsets, offsets[1:] + [st.st_size]))
        headers = {}
        bases = {}
        diffs = defaultdict(list)
        for off in offsets:
            check(stop)
            if off < 16 + count * 32 or ends[off] - off < 20:
                raise ValueError("无效的图像位置")
            f.seek(off)
            headers[off] = f.read(min(64, ends[off] - off))
            if headers[off][:4] == b"CRXG":
                bases[off] = block(off, ends[off] - off, headers[off])
        for off, _, _ in entries:
            hdr = headers[off]
            if off in bases:
                continue
            if hdr[:4] != b"CRXD" or len(hdr) < 44:
                raise ValueError("未识别的立绘差分")
            parent = unpack_from("<I", hdr, 8)[0]
            target = off
            if hdr[32:36] == b"CRXJ":
                target = unpack_from("<I", hdr, 40)[0]
            if parent not in bases or target not in headers:
                raise ValueError("立绘差分缺少关联底图")
            d = block(target + 32, ends[target] - target - 32, headers[target][32:])
            diffs[parent].append((names[off], d))
    sheets = []
    role = path.stem.split("_")[0].upper()
    for off, base in bases.items():
        check(stop)
        title = Path(names[off]).stem
        parts = diffs[off]
        boxes = [r for _, d in parts if (r := intersect(base.rect, d.rect))]
        box = (
            (
                min(r[0] for r in boxes),
                min(r[1] for r in boxes),
                max(r[2] for r in boxes),
                max(r[3] for r in boxes),
            )
            if boxes
            else None
        )
        source = path / names[off]
        layers = [
            Layer(
                CircusAsset(source, base, box),
                title,
                ("服装",),
                *base.rect[:2],
                255,
                0,
                "精确",
            )
        ]
        if box:
            group = (
                ("表情",)
                if box[3] - box[1] <= (base.rect[3] - base.rect[1]) * 0.5
                else ("差分",)
            )
            for name, d in [(names[off], None), *parts]:
                asset = CircusAsset(path / ("variants") / name, base, box, True, d)
                layers.append(
                    Layer(
                        asset,
                        Path(name).stem,
                        group,
                        *box[:2],
                        255,
                        len(layers),
                        "精确",
                    )
                )
        sheets.append(Sheet(role, title, (w, h), layers, source))
    return sheets


def library(job, stop, log, progress):
    import re

    raw_sheets = []
    bad = 0
    for i, p in enumerate(job.containers, 1):
        check(stop)
        try:
            raw_sheets.extend(index_file(p, stop))
        except (ValueError, OSError, IndexError) as e:
            bad += 1
            log("warn", f"{p.name}：{e}")
        progress(i, len(job.containers), "正在读取 CRX 图像目录")

    # Cluster standalone CRXG event CG variants (e.g. dc4_ev_asa01a..c) into multi-diff sheets
    result = []
    singles = defaultdict(list)
    for s in raw_sheets:
        if s.character == "独立插图" and len(s.layers) == 1:
            stem = s.name
            m = re.match(r"^(?:[a-z0-9]+_)?(?:ev|cg|hcg)_([a-z]+)(\d+)", stem, re.I)
            if m:
                role = m[1].upper()
                scene = stem[: m.end()].upper()
            else:
                m2 = re.match(r"^([a-z_]*?[a-z]+)(\d+)", stem, re.I)
                role = m2[1].strip("_").upper() if m2 else "CG"
                scene = (m2[1] + m2[2]).upper() if m2 else stem.upper()
            singles[role, scene, s.size].append(s)
        else:
            result.append(s)

    for (role, scene, sz), group_sheets in sorted(singles.items()):
        grp_name = ("CG",) if len(group_sheets) == 1 else ("CG 底图",)
        layers = []
        for idx, gs in enumerate(group_sheets):
            l0 = gs.layers[0]
            layers.append(
                Layer(
                    l0.asset,
                    gs.name,
                    grp_name,
                    l0.x,
                    l0.y,
                    l0.opacity,
                    idx,
                    l0.match,
                    visible=(idx == 0),
                )
            )
        result.append(Sheet(role, scene, sz, layers, group_sheets[0].source))

    if not result:
        raise ValueError("这组图像还不能读取，没有导入图像。")
    log(
        "success",
        f"已读取 {len(job.containers) - bad} 个文件，共 {len(result)} 个画布",
    )
    return result

"""Artemis PF8 portrait galleries. Read recipes and PNG positions as data."""

import hashlib
import re
import struct
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image

from ..catalog import Layer, Sheet
from ..media import check, validate_size

GALLERY = "pc/ja/extra/exlist.ipt"
NAMES = "system/table/list_windows.tbl"


@dataclass(frozen=True)
class Entry:
    path: Path
    stamp: int
    key: bytes
    offset: int
    length: int

    def read(self, limit):
        if self.path.stat().st_mtime_ns != self.stamp:
            raise ValueError("资源包已更改，请重新打开")
        size = min(limit, self.length)
        with self.path.open("rb") as f:
            f.seek(self.offset)
            raw = f.read(size)
        if len(raw) != size:
            raise ValueError("PF8 文件不完整")
        pixels = np.frombuffer(raw, np.uint8).copy()
        key = np.frombuffer(self.key, np.uint8)
        n = size - size % len(key)
        pixels[:n].reshape(-1, len(key))[:] ^= key
        pixels[n:] ^= key[: size - n]
        return pixels.tobytes()


def index(path, stop):
    st = path.stat()
    with path.open("rb") as f:
        header = f.read(7)
        if len(header) != 7 or header[:3] != b"pf8":
            raise ValueError("不是 PF8 资源包")
        size = int.from_bytes(header[3:], "little")
        if not 4 <= size <= min(32 << 20, st.st_size - 7):
            raise ValueError("PF8 目录大小无效")
        buf = f.read(size)
    count = int.from_bytes(buf[:4], "little")
    if not 0 < count <= (len(buf) - 4) // 17:
        raise ValueError("PF8 目录项数量无效")
    key, pos, entries = hashlib.sha1(buf).digest(), 4, {}
    for _ in range(count):
        check(stop)
        length = int.from_bytes(buf[pos : pos + 4], "little")
        end = pos + 4 + length
        if not 0 < length <= 4096 or end + 12 > len(buf):
            raise ValueError("PF8 文件名越界")
        raw = buf[pos + 4 : end].replace(b"\\", b"/").lower()
        _, offset, length = struct.unpack_from("<III", buf, end)
        pos = end + 12
        if offset < 7 + size or offset + length > st.st_size:
            raise ValueError("PF8 文件范围无效")
        if (
            raw.startswith((b"image/fg/", b"image/ev/", b"image/cg/", b"ev/", b"cg/"))
            or raw in (GALLERY.encode(), NAMES.encode())
        ):
            name = raw.decode("utf-8")
            entries[name] = Entry(path, st.st_mtime_ns, key, offset, length)
    return entries


def _cg_png(name):
    return name.removeprefix("image/").startswith(("ev/", "cg/")) and name.endswith(".png")


def volumes(main, stop, asset_mode="sprite"):
    parts = sorted(main.parent.glob(main.name + ".[0-9][0-9][0-9]"))
    if asset_mode != "cg":
        try:
            return (main, *parts) if GALLERY in index(main, stop) else ()
        except (OSError, ValueError):
            return ()
    usable = []
    matched = False
    for path in (main, *parts):
        try:
            entries = index(path, stop)
        except (OSError, ValueError):
            continue
        usable.append(path)
        if path == main and GALLERY in entries:
            matched = True
        if not matched:
            for name, entry in entries.items():
                if _cg_png(name):
                    check(stop)
                    try:
                        image(name, entry, allow_zero_pos=True)
                    except (OSError, ValueError):
                        continue
                    matched = True
                    break
    return tuple(usable) if matched else ()


def gallery(data):
    # Only the literal fg table: strings, integers, named and positional fields.
    # The game scripts are never evaluated.
    token = re.compile(r'\s*(?:("([^"\\]{0,256})")|(\d+)|([A-Za-z_]\w*)|([{},=]))')
    start = re.search(r"\bfg\s*=\s*\{", data)
    if not start:
        raise ValueError("没有找到立绘鉴赏表")
    pos = start.end()

    def take():
        nonlocal pos
        m = token.match(data, pos)
        if not m:
            raise ValueError("无法读取立绘鉴赏表的字段")
        pos = m.end()
        return m

    def table(depth):
        if depth > 12:
            raise ValueError("立绘鉴赏表嵌套过深")
        fields, i = {}, 0
        while (m := take())[5] != "}":
            if m[4]:
                key = m[4]
                if take()[5] != "=":
                    raise ValueError("立绘鉴赏表缺少赋值符号")
                m = take()
            else:
                i += 1
                key = i
            if m[1]:
                fields[key] = m[2]
            elif m[3]:
                fields[key] = int(m[3])
            elif m[5] == "{":
                fields[key] = table(depth + 1)
            else:
                raise ValueError("不支持的立绘鉴赏表字段")
            sep = take()[5]
            if sep == "}":
                break
            if sep != ",":
                raise ValueError("立绘鉴赏表缺少分隔符")
        return fields

    return table(0)


@dataclass(frozen=True)
class PfsImage:
    entry: Entry
    source: Path
    size: tuple
    x: int
    y: int

    @property
    def thumb(self):
        return self.source

    def open_image(self):
        with Image.open(
            BytesIO(self.entry.read(self.entry.length)), formats=("PNG",)
        ) as im:
            if im.size != self.size:
                raise ValueError("PNG 尺寸与索引不符")
            return im.convert("RGBA")

    def open_thumb(self):
        im = self.open_image()
        im.thumbnail((224, 224), Image.Resampling.LANCZOS)
        return im


def image(name, entry, allow_zero_pos=False):
    if entry.length > 64 << 20:
        raise ValueError("PNG 图层过大")
    buf = entry.read(4096)
    if buf[:16] != b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" or len(buf) < 33:
        raise ValueError("立绘图层没有 PNG 文件头")
    size = struct.unpack_from(">II", buf, 16)
    validate_size(size)
    pos = 33
    while pos + 12 <= len(buf):
        n, kind = struct.unpack_from(">I4s", buf, pos)
        if kind == b"IDAT" or pos + 12 + n > len(buf):
            break
        if kind == b"tEXt" and (
            m := re.fullmatch(
                rb"comment\x00pos,(-?\d+),(-?\d+),(\d+),(\d+)",
                buf[pos + 8 : pos + 8 + n],
            )
        ):
            x, y, w, h = map(int, m.groups())
            if (w, h) == size:
                return PfsImage(entry, entry.path / name, size, x, y)
        pos += 12 + n
    if allow_zero_pos:
        return PfsImage(entry, entry.path / name, size, 0, 0)
    raise ValueError(f"缺少有效的 PNG 坐标：{name}")


def _cg_library(entries, names_map, job, stop, log, progress):
    from collections import defaultdict

    cg_keys = sorted(k for k in entries if _cg_png(k))
    if not cg_keys:
        return []
    clusters = defaultdict(list)
    for idx, k in enumerate(cg_keys, 1):
        if idx % 32 == 0:
            check(stop)
        parts = k.removeprefix("image/").split("/")
        stem = Path(parts[-1]).stem
        folder = parts[1] if len(parts) > 2 else stem
        is_zoom = stem.lower().startswith("z") and not folder.lower().startswith("z")

        # Extract character token (e.g. ev_ivu_c01 -> ivu -> イヴ)
        m_role = re.match(r"^(?:ev|cg|hcg)[_-]([a-z0-9]+?)(?:[_-][a-z]?\d+.*)?$", folder, re.I)
        code = m_role[1].lower() if m_role else ""
        role = names_map.get(code) or (code.upper() if code else folder[:6].upper())
        scene = (folder.upper() + (" (特写)" if is_zoom else "")) if len(parts) > 2 else stem[:6].upper()

        try:
            im = image(k, entries[k], allow_zero_pos=True)
        except ValueError:
            continue
        clusters[role, scene].append((stem, im))
        if idx == 1 or idx == len(cg_keys) or idx % 64 == 0:
            progress(idx, len(cg_keys), "正在扫描 PF8 事件 CG")

    sheets = []
    for (role, scene), items in sorted(clusters.items()):
        x0 = min(im.x for _, im in items)
        y0 = min(im.y for _, im in items)
        size = (
            max(im.x + im.size[0] for _, im in items) - x0,
            max(im.y + im.size[1] for _, im in items) - y0,
        )
        try:
            validate_size(size)
        except ValueError:
            continue
        layers = []
        base_size = items[0][1].size
        for rank, (stem, im) in enumerate(items):
            is_patch = rank > 0 and im.size != base_size
            grp = ("表情",) if is_patch else (("CG",) if len(items) == 1 else ("CG 底图",))
            layers.append(
                Layer(
                    im,
                    stem,
                    grp,
                    im.x - x0,
                    im.y - y0,
                    255,
                    rank,
                    "原始坐标",
                    visible=(rank == 0),
                )
            )
        sheets.append(Sheet(role, scene, size, layers, job.containers[0] / scene))
    return sheets


def library(job, stop, log, progress):
    entries = {}
    for path in job.containers:
        entries.update(index(path, stop))
    names = {}
    if NAMES in entries:
        data = entries[NAMES].read(2 << 20).decode("utf-8-sig")
        names = dict(
            re.findall(
                r'(\w+)\s*=\s*\{\s*"([^"]+)"\s*,\s*id\s*=\s*\d+\s*,\s*path\s*=\s*":vo/\1/"',
                data,
            )
        )
    if getattr(job, "asset_mode", "sprite") == "cg":
        cg_sheets = _cg_library(entries, names, job, stop, log, progress)
        if cg_sheets:
            log("success", f"已读取 {len(cg_sheets)} 组 CG 画布")
            return cg_sheets
        if GALLERY not in entries:
            raise ValueError("PF8 分卷中没有可读取的 CG 图像")
        log("warn", "未在 PF8 包内找到独立 CG 目录，回退读取立绘")
    table = gallery(entries[GALLERY].read(2 << 20).decode("utf-8-sig"))
    sheets, images = [], {}
    roles = [v for k, v in table.items() if isinstance(k, int)]
    for number, role in enumerate(roles, 1):
        match = re.fullmatch(r":fg/(\w+)/", role["path"])
        if not match:
            continue
        code = match[1]
        for scale in table["size"].values():
            for pose in role["pose"].values():
                check(stop)
                side, arms = pose[1], pose[2]
                prefix = f"image/fg/{code}/{scale}/"
                clothing, faces, extras = {}, {}, {}

                def part(target, key, title, default=False, folder=prefix):
                    check(stop)
                    if key in target:
                        return
                    name = folder + key + ".png"
                    if name not in entries:
                        return
                    if name not in images:
                        images[name] = image(name, entries[name])
                    target[key] = (images[name], title, default)

                for outfit in role["fuku"].values():
                    base, _, extra = outfit.partition("|")
                    first = not clothing
                    part(
                        clothing,
                        role["head"] + scale + side + base + arms + "0",
                        f"服装 {base}",
                        first,
                    )
                    if extra:
                        part(extras, side + extra, f"配件 {extra}", first)
                for expression in role["face"][side].values():
                    part(faces, expression, expression, not faces)
                if not clothing or not faces:
                    log("warn", f"{code} {scale}/{side}{arms}：缺少服装或表情")
                    continue
                parts = [
                    (im, name, visible, group)
                    for group, options in (
                        ("服装", clothing),
                        ("表情", faces),
                        ("配件", extras),
                    )
                    for im, name, visible in options.values()
                ]
                # Use one shared sprite canvas across all selections, including
                # art above or below the game's visible screen on close-ups.
                x0 = min(im.x for im, *_ in parts)
                y0 = min(im.y for im, *_ in parts)
                size = (
                    max(im.x + im.size[0] for im, *_ in parts) - x0,
                    max(im.y + im.size[1] for im, *_ in parts) - y0,
                )
                validate_size(size)
                layers = [
                    Layer(
                        im,
                        name,
                        (group,),
                        im.x - x0,
                        im.y - y0,
                        255,
                        i,
                        "原始坐标",
                        visible,
                    )
                    for i, (im, name, visible, group) in enumerate(parts)
                ]
                view = {"no": "标准", "z1": "近景", "z2": "特写"}.get(scale, scale)
                title = f"{view} 姿态{side.upper()} 手势{arms}"
                sheets.append(
                    Sheet(
                        names.get(code, code),
                        title,
                        size,
                        layers,
                        job.containers[0] / prefix / (side + arms),
                    )
                )
        progress(number, len(roles), "正在读取立绘鉴赏表和图层坐标")
    if not sheets:
        raise ValueError("这个资源包没有可拼装的立绘")
    log("success", f"已读取 {len(sheets)} 个立绘画布；按需打开原包中的图层。")
    return sheets

"""Pure-Python decoder for Favorite View Point (FVP) .bin archives and hzc1 / NVSG images."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
from struct import unpack_from
import zlib

import numpy as np
from PIL import Image

from ..catalog import Layer, Sheet
from ..media import check, validate_size

HZC1_MAGIC = b"hzc1"
NVSG_MAGIC = b"NVSG"
FACE_SUFFIXES = ("_表情", "_F", "_face")
CG_SCENE_RE = re.compile(r"^(.+?_[a-z]{0,3}\d{2,4})(?:[a-z]\d*)?$", re.I)
UI_PATCH_PREFIXES = (
    "sys",
    "opt",
    "title",
    "conf",
    "save",
    "load",
    "log",
    "menu",
    "btn",
    "win",
    "wnd",
    "cur",
    "num",
    "font",
    "msk",
    "mask",
    "ef_",
    "bl_",
    "a_bu",
)


def read_fvp_index(file) -> list[tuple[str, int, int]]:
    size = file.seek(0, 2)
    if size < 24:
        raise ValueError("不是有效的 FVP 封包")
    file.seek(0)
    head = file.read(20)
    count, str_size = unpack_from("<II", head, 0)
    if not (0 < count <= 200000 and count <= str_size <= 32 * 1024 * 1024):
        raise ValueError("不是有效的 FVP 封包头")
    table_end = 8 + count * 12 + str_size
    if table_end > size:
        raise ValueError("FVP 索引表越界")
    noff0, doff0, dsz0 = unpack_from("<III", head, 8)
    if noff0 != 0 or doff0 != table_end or doff0 + dsz0 > size:
        raise ValueError("FVP 首条目偏移不匹配")

    file.seek(8)
    rec_bytes = file.read(count * 12)
    names_blob = file.read(str_size)
    if len(rec_bytes) != count * 12 or len(names_blob) != str_size:
        raise ValueError("FVP 索引读取不完整")

    entries: list[tuple[str, int, int]] = []
    for i in range(count):
        noff, doff, dsz = unpack_from("<III", rec_bytes, i * 12)
        if noff >= str_size or doff < table_end or doff + dsz > size:
            raise ValueError("FVP 条目越界")
        nul = names_blob.find(b"\x00", noff)
        raw_name = names_blob[noff : nul if nul != -1 else str_size]
        name = raw_name.decode("cp932", "replace").strip()
        if name:
            entries.append((name, doff, dsz))
    return entries


def inspect_nvsg_header(buf: bytes) -> tuple[int, int, int, int, int, int] | None:
    """Return (fmt, width, height, offset_x, offset_y, frame_count) for an hzc1+NVSG block."""
    if len(buf) < 44 or buf[:4] != HZC1_MAGIC:
        return None
    _uncomp, hdr_len = unpack_from("<II", buf, 4)
    if hdr_len < 32 or len(buf) < 12 + hdr_len or buf[12:16] != NVSG_MAGIC:
        return None
    fmt, w, h, ox, oy, _u1, _u2, entry_count = unpack_from("<HHHHHHHH", buf, 18)
    if fmt not in (0, 1, 2, 3, 4) or w < 1 or h < 1:
        return None
    frames = max(1, entry_count) if fmt == 2 else 1
    return fmt, w, h, ox, oy, frames


def is_fvp_image_archive(path: Path) -> bool:
    if path.suffix.lower() != ".bin":
        return False
    stem = path.stem.lower()
    if stem.startswith(("bgm", "se", "voice", "sound", "mov", "sys", "scr")):
        return False
    try:
        with path.open("rb") as f:
            entries = read_fvp_index(f)
            step = max(1, len(entries) // 12)
            for _, off, sz in entries[::step][:12]:
                if sz < 44:
                    continue
                f.seek(off)
                if inspect_nvsg_header(f.read(44)) is not None:
                    return True
    except (OSError, ValueError):
        return False
    return False


def select_fvp_containers(all_bins: list[Path], asset_mode: str) -> tuple[Path, ...]:
    by_name = {p.stem.lower(): p for p in all_bins}
    patches = [p for p in all_bins if p.stem.lower().startswith("patch")]

    if asset_mode == "cg":
        vis = [
            p
            for p in all_bins
            if p.stem.lower().startswith(("graph_vis", "vis"))
        ]
        if vis:
            return tuple([*vis, *patches])
        if "graph" in by_name:
            return tuple([by_name["graph"], *patches])
        return tuple(all_bins)

    bs = [
        p
        for p in all_bins
        if p.stem.lower().startswith(("graph_bs", "graph_sd", "bs", "chr"))
    ]
    if bs:
        return tuple([*bs, *patches])
    if "graph" in by_name:
        return tuple([by_name["graph"], *patches])
    return tuple(all_bins)


@lru_cache(maxsize=10)
def _decompress_nvsg(archive: Path, stamp: int, offset: int, length: int) -> tuple[int, int, int, int, bytes]:
    if archive.stat().st_mtime_ns != stamp:
        raise ValueError("资源封包已变化，请重新打开游戏")
    with archive.open("rb") as f:
        f.seek(offset)
        raw = f.read(length)
    if len(raw) != length:
        raise ValueError("FVP 图像数据读取不完整")
    info = inspect_nvsg_header(raw[:44])
    if info is None:
        raise ValueError("不是有效的 hzc1/NVSG 图像")
    fmt, w, h, _ox, _oy, frames = info
    hdr_len = unpack_from("<I", raw, 8)[0]
    pixel_bytes = zlib.decompress(raw[12 + hdr_len :])
    return fmt, w, h, frames, pixel_bytes


@dataclass(frozen=True)
class FvpAsset:
    archive: Path
    stamp: int
    name: str
    offset: int
    length: int
    size: tuple[int, int]
    frame: int = 0

    @property
    def source(self) -> Path:
        suffix = f"#{self.frame}" if self.frame else ""
        return self.archive / f"{self.name}{suffix}"

    @property
    def thumb(self) -> Path:
        return self.source

    def open_image(self) -> Image.Image:
        fmt, w, h, frames, buf = _decompress_nvsg(
            self.archive, self.stamp, self.offset, self.length
        )
        if (w, h) != self.size:
            raise ValueError("FVP 图像尺寸与索引头不一致")

        if fmt == 0:
            arr = np.frombuffer(buf, dtype=np.uint8, count=w * h * 3).reshape((h, w, 3))
            rgba = np.empty((h, w, 4), dtype=np.uint8)
            rgba[..., :3] = arr[..., ::-1]
            rgba[..., 3] = 255
            return Image.fromarray(rgba)

        if fmt in (1, 2):
            idx = min(max(0, self.frame), frames - 1)
            stride = w * h * 4
            chunk = buf[idx * stride : (idx + 1) * stride]
            arr = np.frombuffer(chunk, dtype=np.uint8, count=stride).reshape((h, w, 4))
            rgba = np.ascontiguousarray(arr[..., [2, 1, 0, 3]])
            return Image.fromarray(rgba)

        if fmt in (3, 4):
            arr = np.frombuffer(buf, dtype=np.uint8, count=w * h).reshape((h, w))
            if fmt == 4:
                arr = np.where(arr > 0, np.uint8(255), np.uint8(0))
            rgba = np.empty((h, w, 4), dtype=np.uint8)
            rgba[..., :3] = arr[..., None]
            rgba[..., 3] = 255
            return Image.fromarray(rgba)

        raise ValueError(f"不支持的 NVSG 像素类型：{fmt}")

    def open_thumb(self) -> Image.Image:
        im = self.open_image()
        box = im.getbbox()
        if box and box != (0, 0, *im.size):
            im = im.crop(box)
        im.thumbnail((224, 224), Image.Resampling.LANCZOS)
        return im


def _split_char_and_pose(name: str) -> tuple[str, str]:
    if name.startswith("CHR_"):
        rest = name[4:]
        if "_" in rest:
            char, pose = rest.split("_", 1)
            return char, pose
        return rest, name
    if name.startswith("SD_"):
        rest = name[3:]
        if "_" in rest:
            char, pose = rest.split("_", 1)
            return f"{char} (SD)", pose
        return f"{rest} (SD)", name
    if "_" in name:
        char, pose = name.split("_", 1)
        return char, pose
    return "立绘", name


def _cg_char_and_scene(name: str) -> tuple[str, str]:
    char = name.split("_", 1)[0].upper() if "_" in name else "CG"
    m = CG_SCENE_RE.match(name)
    scene = m[1] if m else name
    return char, scene


def library(job, stop, log, progress) -> list[Sheet]:
    cg_mode = getattr(job, "asset_mode", "sprite") == "cg"
    explicit = job.root.is_file()

    # Later containers (e.g. patch.bin) override earlier entries of the same name
    catalog_map: dict[str, tuple[Path, int, int, int, tuple[int, int, int, int, int, int]]] = {}
    ordered_names: list[str] = []

    for idx, arc in enumerate(job.containers, 1):
        check(stop)
        is_patch = arc.stem.lower().startswith("patch") and len(job.containers) > 1
        stamp = arc.stat().st_mtime_ns
        with arc.open("rb") as f:
            entries = read_fvp_index(f)
            for i, (name, off, sz) in enumerate(entries):
                if i % 256 == 0:
                    check(stop)
                if sz < 44:
                    continue
                low_n = name.lower()
                if is_patch and name not in catalog_map:
                    if cg_mode:
                        if not re.search(r"_[a-z]{0,3}\d{2,4}[a-z]?\d*$", low_n) or low_n.startswith(UI_PATCH_PREFIXES):
                            continue
                    else:
                        if not low_n.startswith(("chr_", "sd_")):
                            continue
                f.seek(off)
                info = inspect_nvsg_header(f.read(44))
                if info is None:
                    continue
                validate_size((info[1], info[2]))
                if name not in catalog_map:
                    ordered_names.append(name)
                catalog_map[name] = (arc, stamp, off, sz, info)
        progress(idx, len(job.containers), "正在读取 FVP 封包索引")

    sheets: list[Sheet] = []

    if cg_mode:
        grouped: dict[tuple[str, str, tuple[int, int]], list[FvpAsset]] = defaultdict(list)
        for name in ordered_names:
            arc, stamp, off, sz, (fmt, w, h, _ox, _oy, _frames) = catalog_map[name]
            low = name.lower()
            if not explicit:
                if w < 640 or h < 480 or w < h:
                    continue
                if low.startswith(("bg", "chr_", "sd_")) or re.match(r"^\d{4,6}w", low):
                    continue
            char, scene = _cg_char_and_scene(name)
            asset = FvpAsset(arc, stamp, name, off, sz, (w, h), 0)
            grouped[(char, scene, (w, h))].append(asset)

        for (char, scene, canvas_sz), assets in sorted(
            grouped.items(), key=lambda item: (item[0][0], item[0][1])
        ):
            layers = [
                Layer(
                    a,
                    a.name,
                    ("CG 差分",),
                    0,
                    0,
                    255,
                    rank,
                    "原图",
                    visible=(rank == 0),
                )
                for rank, a in enumerate(assets)
            ]
            sheets.append(Sheet(char, scene, canvas_sz, layers, assets[0].source))
    else:
        face_map: dict[str, str] = {}
        face_entry_names: set[str] = set()
        for name in ordered_names:
            _arc, _stamp, _off, _sz, (fmt, *_rest) = catalog_map[name]
            for suf in FACE_SUFFIXES:
                if name.endswith(suf) and name[: -len(suf)] in catalog_map:
                    face_map[name[: -len(suf)]] = name
                    face_entry_names.add(name)
                    break

        for name in ordered_names:
            if name in face_entry_names:
                continue
            arc, stamp, off, sz, (fmt, w, h, _ox, _oy, frames) = catalog_map[name]
            low = name.lower()
            if not explicit:
                if fmt not in (1, 2) or h < 200:
                    continue
                if re.match(r"^\d{4,6}w", low):
                    continue
            char, pose = _split_char_and_pose(name)
            base_asset = FvpAsset(arc, stamp, name, off, sz, (w, h), 0)
            layers = [
                Layer(
                    base_asset,
                    pose,
                    ("身体 / 服装",),
                    0,
                    0,
                    255,
                    0,
                    "原图",
                    visible=True,
                )
            ]
            face_name = face_map.get(name)
            if face_name:
                f_arc, f_stamp, f_off, f_sz, (f_fmt, fw, fh, fox, foy, f_frames) = catalog_map[face_name]
                for f_idx in range(f_frames):
                    f_asset = FvpAsset(f_arc, f_stamp, face_name, f_off, f_sz, (fw, fh), f_idx)
                    layers.append(
                        Layer(
                            f_asset,
                            f"表情 {f_idx + 1:02d}",
                            ("表情",),
                            fox,
                            foy,
                            255,
                            f_idx + 1,
                            "精确",
                            visible=(f_idx == 0),
                        )
                    )
            sheets.append(Sheet(char, pose, (w, h), layers, base_asset.source))

    if not sheets:
        label_kind = "事件 CG" if cg_mode else "人物立绘"
        raise ValueError(f"未在 FVP 封包中找到可读取的{label_kind}")

    log("success", f"已加载 {len(sheets)} 个 FVP 画布。")
    return sheets

"""Pure-Python decoder for Favorite View Point (FVP) .bin archives and hzc1 / NVSG images."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
import hashlib
from pathlib import Path
import re
from struct import unpack_from
import zlib

import numpy as np
from PIL import Image

from ..catalog import Layer, Sheet, VariantEntry
from ..media import check, validate_size

HZC1_MAGIC = b"hzc1"
NVSG_MAGIC = b"NVSG"
FACE_SUFFIXES = ("_表情", "_F", "_face")
CG_SCENE_RE = re.compile(r"^(.+?_[a-z]{0,3}\d{2,4})(?:[a-z]\d*)?$", re.I)
PREFERRED_OUTFITS = ("私服", "夏私服", "冬私服", "制服", "夏制服", "冬制服")
SCALE_ORDER = {"标准": 0, "M": 1, "L": 2, "U": 3, "S": 4, "C": 5, "R": 6}
POSE_PRIORITY = {
    "基": 0,
    "基２": 1,
    "基３": 2,
    "喜": 3,
    "悲": 4,
    "怒": 5,
    "驚": 6,
    "照": 7,
    "幼少": 8,
    "幼少２": 9,
    "幼少基": 10,
}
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
            if p.stem.lower().startswith(("graph_vis", "graph_sd", "vis"))
        ]
        if vis:
            return tuple([*vis, *patches])
        if "graph" in by_name:
            return tuple([by_name["graph"], *patches])
        return tuple(all_bins)

    bs = [
        p
        for p in all_bins
        if p.stem.lower().startswith(("graph_bs", "bs", "chr"))
    ]
    if not bs:
        bs = [p for p in all_bins if p.stem.lower().startswith("graph_sd")]
    if bs:
        return tuple([*bs, *patches])
    if "graph" in by_name:
        return tuple([by_name["graph"], *patches])
    return tuple(all_bins)


@lru_cache(maxsize=12)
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


def _slice_sha256(archive: Path, offset: int, length: int) -> str:
    h = hashlib.sha256()
    with archive.open("rb") as f:
        f.seek(offset)
        rem = length
        while rem > 0:
            chunk = f.read(min(262144, rem))
            if not chunk:
                break
            h.update(chunk)
            rem -= len(chunk)
    return h.hexdigest()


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


def _parse_fvp_sprite_name(name: str) -> tuple[str, str, str, str]:
    """Parse FVP sprite name into (character, pose, outfit, scale)."""
    if name.startswith("CHR_"):
        parts = name[4:].split("_")
        char = parts[0] if parts else "角色"
        rest = parts[1:]
    elif name.startswith("SD_"):
        parts = name[3:].split("_")
        char = f"{parts[0]} (SD)" if parts else "SD"
        rest = parts[1:]
    elif "_" in name:
        char, tail_s = name.split("_", 1)
        rest = tail_s.split("_")
    else:
        return "立绘", name, "默认", "标准"

    if len(rest) >= 2:
        pose = rest[0]
        tail = "_".join(rest[1:])
    elif len(rest) == 1:
        pose = rest[0]
        tail = "默认"
    else:
        pose = "默认"
        tail = "默认"

    if tail.endswith(("吹出C", "吹出L", "吹出R")):
        pose = f"{pose} (吹出)"
        scale = tail[-1]
        outfit = tail[:-3].rstrip("_") or "默认"
    elif len(tail) >= 2 and tail[-1] in ("L", "U", "M", "S") and (ord(tail[-2]) > 127 or tail[-2] == "_"):
        scale = tail[-1]
        outfit = tail[:-1].rstrip("_") or "默认"
    else:
        scale = "标准"
        outfit = tail or "默认"

    return char, pose, outfit, scale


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
                if low.startswith(("bg", "chr_")) or re.match(r"^\d{4,6}w", low):
                    continue
                # Keep full-frame RGB SD Event CGs (e.g. SD_e001a), skip transparent chibi sprites
                if low.startswith("sd_") and fmt != 0:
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
            for suf in FACE_SUFFIXES:
                if name.endswith(suf) and name[: -len(suf)] in catalog_map:
                    face_map[name[: -len(suf)]] = name
                    face_entry_names.add(name)
                    break

        # Collect raw candidates grouped by (char, pose)
        pose_buckets: dict[tuple[str, str], list[tuple[str, str, str]]] = defaultdict(list)
        for name in ordered_names:
            if name in face_entry_names:
                continue
            arc, stamp, off, sz, (fmt, w, h, _ox, _oy, _frames) = catalog_map[name]
            low = name.lower()
            if not explicit:
                if fmt not in (1, 2) or h < 200:
                    continue
                if re.match(r"^\d{4,6}w", low):
                    continue
            char, pose, outfit, scale = _parse_fvp_sprite_name(name)
            pose_buckets[(char, pose)].append((outfit, scale, name))

        def _pose_sort_key(item: tuple[tuple[str, str], list]) -> tuple[str, int, int, str]:
            char, pose = item[0]
            is_bubble = 1 if "(吹出)" in pose else 0
            prio = POSE_PRIORITY.get(pose, 50)
            return (char, is_bubble, prio, pose)

        total_variants = 0
        deduped_aliases = 0

        for (char, pose), raw_items in sorted(pose_buckets.items(), key=_pose_sort_key):
            check(stop)
            # Deduplicate byte-identical script aliases within the same scale (e.g. 私服_ネコ vs 私服ネコ)
            by_size_sig: dict[tuple, list[tuple[str, str, str]]] = defaultdict(list)
            for outfit, scale, name in raw_items:
                arc, _st, _off, sz, (_fmt, w, h, ox, oy, _fr) = catalog_map[name]
                fname = face_map.get(name)
                fsz = catalog_map[fname][3] if fname else 0
                by_size_sig[(scale, sz, fsz, w, h, ox, oy)].append((outfit, scale, name))

            discard_names: set[str] = set()
            for _sig, group in by_size_sig.items():
                if len(group) < 2:
                    continue
                by_hash: dict[tuple[str, str], list[tuple[str, str, str]]] = defaultdict(list)
                for outfit, scale, name in group:
                    arc, _st, off, sz, _inf = catalog_map[name]
                    b_hash = _slice_sha256(arc, off, sz)
                    fname = face_map.get(name)
                    if fname:
                        f_arc, _fst, f_off, f_sz, _finf = catalog_map[fname]
                        f_hash = _slice_sha256(f_arc, f_off, f_sz)
                    else:
                        f_hash = ""
                    by_hash[(b_hash, f_hash)].append((outfit, scale, name))
                for dup_list in by_hash.values():
                    if len(dup_list) > 1:
                        # Prefer cleaner name without extra underscores (e.g. 私服ネコ over 私服_ネコ)
                        dup_list.sort(key=lambda x: (x[0].count("_"), len(x[0]), x[0]))
                        for _, _, drop_nm in dup_list[1:]:
                            discard_names.add(drop_nm)
                            deduped_aliases += 1

            kept = [(o, sc, nm) for o, sc, nm in raw_items if nm not in discard_names]
            if not kept:
                continue

            # Preserve outfit discovery order; order scales canonically
            outfit_order = list(dict.fromkeys(o for o, _, _ in kept))
            outfit_rank = {o: i for i, o in enumerate(outfit_order)}
            kept.sort(key=lambda x: (outfit_rank[x[0]], SCALE_ORDER.get(x[1], 99), x[1]))

            variant_entries: list[VariantEntry] = []
            single_only = len(kept) == 1

            for outfit, scale, name in kept:
                arc, stamp, off, sz, (_fmt, w, h, _ox, _oy, _frames) = catalog_map[name]
                base_asset = FvpAsset(arc, stamp, name, off, sz, (w, h), 0)
                face_name = face_map.get(name)
                body_group = ("身体 / 服装",) if single_only else ("底图",)
                layers: list[Layer] = [
                    Layer(
                        base_asset,
                        outfit if outfit != "默认" else pose,
                        body_group,
                        0,
                        0,
                        255,
                        0,
                        "原图",
                        visible=True,
                    )
                ]
                if face_name:
                    f_arc, f_stamp, f_off, f_sz, (_ffmt, fw, fh, fox, foy, f_frames) = catalog_map[face_name]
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
                if single_only:
                    sub_name = pose
                elif scale == "标准":
                    sub_name = f"{pose}-{outfit}"
                else:
                    sub_name = f"{pose}-{outfit}-{scale}"

                sub_sheet = Sheet(char, sub_name, (w, h), layers, base_asset.source)
                variant_entries.append(VariantEntry(outfit=outfit, scale=scale, sheet=sub_sheet))
                total_variants += 1

            if single_only and variant_entries[0].outfit == "默认" and variant_entries[0].scale == "标准":
                sheets.append(variant_entries[0].sheet)
                continue

            # Choose preferred initial variant (standard outfit + 标准 scale)
            pref_out = next((o for o in PREFERRED_OUTFITS if o in outfit_order), outfit_order[0])
            pref_candidates = [v for v in variant_entries if v.outfit == pref_out]
            default_var = next(
                (v for v in pref_candidates if v.scale == "标准"),
                next((v for v in pref_candidates if v.scale == "L"), pref_candidates[0]),
            )
            sheets.append(
                Sheet(
                    character=char,
                    name=pose,
                    size=default_var.sheet.size,
                    layers=default_var.sheet.layers,
                    source=default_var.sheet.source,
                    variants=tuple(variant_entries),
                )
            )

        if deduped_aliases:
            log("info", f"已自动合并 {deduped_aliases} 个同字节服装别名条目")

    if not sheets:
        label_kind = "事件 CG" if cg_mode else "人物立绘"
        raise ValueError(f"未在 FVP 封包中找到可读取的{label_kind}")

    if cg_mode:
        log("success", f"已加载 {len(sheets)} 组 FVP 事件 CG。")
    else:
        log("success", f"已加载 {len(sheets)} 组 FVP 姿态（含 {total_variants} 套服装尺寸组合）。")
    return sheets

"""Pure-Python decoder for Nitroplus BUCKTICK-XORed NPA archives (e.g. Steins;Gate cg.npa / cgex.npa)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path, PurePosixPath
import re
from struct import unpack, unpack_from

import numpy as np
from PIL import Image

from ..catalog import Layer, Sheet
from ..media import check, validate_size

NPA_XOR_KEY = bytes((~b) & 0xFF for b in b"BUCKTICK")
_KEY_ARR = np.frombuffer(NPA_XOR_KEY, dtype=np.uint8)
NON_ART_NPA_STEMS = {"bgm", "voice", "se", "sound", "nss", "movie", "sysse", "script"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}


def _xor_bytes(raw: bytes) -> bytes:
    if not raw:
        return b""
    arr = np.frombuffer(raw, dtype=np.uint8)
    return (arr ^ np.resize(_KEY_ARR, len(arr))).tobytes()


def is_npa_archive(path: Path) -> bool:
    if path.suffix.lower() != ".npa":
        return False
    try:
        file_size = path.stat().st_size
        if file_size < 32:
            return False
        with path.open("rb") as f:
            head = f.read(min(96, file_size))
    except OSError:
        return False
    if len(head) < 16 or head.startswith(b"NPA\x01"):
        return False
    hdr_len = unpack_from("<I", head, 0)[0]
    if not (20 <= hdr_len <= 32 * 1024 * 1024 and 4 + hdr_len <= file_size):
        return False
    dec = _xor_bytes(head[4:])
    count, first_nlen = unpack_from("<II", dec, 0)
    if not (0 < count <= 250000 and 1 <= first_nlen <= 260):
        return False
    sample = dec[8 : min(len(dec), 8 + first_nlen)]
    return bool(sample) and all(b >= 0x20 for b in sample)


def select_npa_containers(npas: list[Path], asset_mode: str) -> tuple[Path, ...]:
    art = [p for p in npas if p.stem.lower() not in NON_ART_NPA_STEMS]
    if not art:
        return ()

    def rank(p: Path) -> tuple[int, str]:
        s = p.stem.lower()
        if s == "cg":
            return (0, s)
        if s == "cgex":
            return (1, s)
        if s.startswith("cg"):
            return (2, s)
        return (3, s)

    art.sort(key=rank)
    return tuple(art)


@dataclass(frozen=True)
class NpaEntry:
    archive: Path
    stamp: int
    archive_tag: str
    rel_path: str
    offset: int
    size: int


def read_npa_index(path: Path) -> list[NpaEntry]:
    stamp = path.stat().st_mtime_ns
    file_size = path.stat().st_size
    with path.open("rb") as f:
        if file_size < 24:
            raise ValueError("不是有效的 NPA 封包")
        hdr_len = unpack("<I", f.read(4))[0]
        if not (20 <= hdr_len <= 32 * 1024 * 1024 and 4 + hdr_len <= file_size):
            raise ValueError("NPA 索引头长度无效")
        hdr = _xor_bytes(f.read(hdr_len))

    count = unpack_from("<I", hdr, 0)[0]
    pos = 4
    tag = path.stem.lower()
    entries: list[NpaEntry] = []
    for _ in range(count):
        if pos + 4 > len(hdr):
            raise ValueError("NPA 索引记录不完整")
        nlen = unpack_from("<I", hdr, pos)[0]
        pos += 4
        if nlen < 1 or pos + nlen + 12 > len(hdr):
            raise ValueError("NPA 条目名称越界")
        rel = hdr[pos : pos + nlen].decode("cp932", "replace").replace("\\", "/").strip("/")
        pos += nlen
        size, offset, _unk = unpack_from("<III", hdr, pos)
        pos += 12
        if size > 0 and offset + size <= file_size:
            entries.append(NpaEntry(path, stamp, tag, rel, offset, size))
    return entries


def _read_entry_bytes(entry: NpaEntry) -> bytes:
    if entry.archive.stat().st_mtime_ns != entry.stamp:
        raise ValueError("封包已变更，请重新打开游戏")
    with entry.archive.open("rb") as f:
        f.seek(entry.offset)
        return _xor_bytes(f.read(entry.size))


@lru_cache(maxsize=48)
def _decode_rgba(archive: Path, stamp: int, offset: int, size: int) -> Image.Image:
    if archive.stat().st_mtime_ns != stamp:
        raise ValueError("封包已变更，请重新打开游戏")
    with archive.open("rb") as f:
        f.seek(offset)
        raw = _xor_bytes(f.read(size))
    with Image.open(BytesIO(raw)) as im:
        return im.convert("RGBA")


def _probe_size(entry: NpaEntry) -> tuple[int, int]:
    raw = _read_entry_bytes(entry)
    with Image.open(BytesIO(raw)) as im:
        validate_size(im.size)
        return im.size


@dataclass(frozen=True)
class NpaAsset:
    entry: NpaEntry
    label_path: Path
    size: tuple[int, int]
    face_focus: bool = False

    @property
    def source(self) -> Path:
        return self.label_path

    @property
    def thumb(self) -> Path:
        return self.label_path

    def open_image(self) -> Image.Image:
        return _decode_rgba(
            self.entry.archive,
            self.entry.stamp,
            self.entry.offset,
            self.entry.size,
        ).copy()

    def focus_bounds(self) -> tuple[int, int, int, int] | None:
        if not self.face_focus:
            return None
        im = _decode_rgba(
            self.entry.archive,
            self.entry.stamp,
            self.entry.offset,
            self.entry.size,
        )
        box = im.getchannel("A").getbbox()
        if not box:
            return None
        x1, y1, x2, y2 = box
        bw, bh = x2 - x1, y2 - y1
        if bh > 180 and bw > 100:
            side = max(140, min(bw, int(bh * 0.42)))
            cx = (x1 + x2) // 2
            hx1 = max(0, cx - side // 2)
            hx2 = min(im.width, hx1 + side)
            hy2 = min(y2, y1 + side)
            return (hx1, y1, hx2, hy2)
        return box

    def open_thumb(self) -> Image.Image:
        im = self.open_image()
        if self.face_focus:
            box = im.getchannel("A").getbbox()
            if box:
                x1, y1, x2, y2 = box
                bw, bh = x2 - x1, y2 - y1
                if bh > 180 and bw > 100:
                    side = max(160, min(bw, int(bh * 0.48)))
                    cx = (x1 + x2) // 2
                    hx1 = max(0, cx - side // 2)
                    hx2 = min(im.width, hx1 + side)
                    hy2 = min(y2, y1 + side)
                    im = im.crop((hx1, y1, hx2, hy2))
                else:
                    im = im.crop(box)
        im.thumbnail((224, 224), Image.Resampling.LANCZOS)
        return im


def _split_sprite_stem(stem: str) -> tuple[str, str, str]:
    """Split e.g. 'crs_ala01a' -> ('CRS', 'crs_ala', '01a')."""
    if "_" in stem:
        char_part, rest = stem.split("_", 1)
        m = re.match(r"^([A-Za-z]+)(\d+.*)$", rest)
        if m:
            return char_part.upper(), f"{char_part}_{m.group(1)}", m.group(2)
        return char_part.upper(), stem, stem
    m = re.match(r"^([A-Za-z]+)(\d+.*)$", stem)
    if m:
        return m.group(1).upper(), m.group(1), m.group(2)
    return "角色", stem, stem


def _split_cg_stem(sub_kind: str, stem: str) -> tuple[str, str]:
    """Return (role_label, scene_group_name) for CG entries."""
    if sub_kind == "ibg":
        m = re.match(r"^(ibg\d+)", stem, re.I)
        return "IBG 插图", (m.group(1).lower() if m else stem)
    m = re.match(r"^(ev_[a-z]+\d+)", stem, re.I)
    if m:
        prefix = m.group(1).lower()
        sub = re.match(r"^ev_([a-z]+)\d+$", prefix)
        cat = f"EV ({sub.group(1).upper()})" if sub else "EV 事件 CG"
        return cat, prefix
    m2 = re.match(r"^([a-z_]+\d+)", stem, re.I)
    return "EV 事件 CG", (m2.group(1) if m2 else stem)


def library(job, stop, log, progress) -> list[Sheet]:
    containers = [Path(p) for p in job.containers if Path(p).is_file()]
    if not containers:
        raise ValueError("未找到可用的 NPA 图像封包")

    cg_mode = getattr(job, "asset_mode", "sprite") == "cg"
    all_entries: list[NpaEntry] = []
    for arc in containers:
        check(stop)
        progress(0, len(containers), f"读取 NPA 索引：{arc.name}")
        try:
            all_entries.extend(read_npa_index(arc))
        except (OSError, ValueError) as e:
            log("warn", f"{arc.name}：{e}")

    # Filter entries by mode and deduplicate identical payloads across cg.npa / cgex.npa
    kept: list[tuple[str, str, NpaEntry, bool]] = []
    # Each item: (sub_kind, norm_rel_inside_kind, entry, is_alt_pack)
    seen_primary: dict[tuple[str, str], NpaEntry] = {}

    for ent in all_entries:
        p = PurePosixPath(ent.rel_path)
        if p.suffix.lower() not in IMAGE_EXTS:
            continue
        parts = [seg.lower() for seg in p.parts]
        if len(parts) < 2:
            continue
        sub_kind = parts[1] if parts[0].startswith("cg") else parts[0]
        inner_rel = "/".join(p.parts[2:]) if parts[0].startswith("cg") and len(p.parts) > 2 else p.name

        if cg_mode:
            if sub_kind not in {"ev", "ibg"}:
                continue
        else:
            if sub_kind != "st":
                continue

        key = (sub_kind, inner_rel.lower())
        prev = seen_primary.get(key)
        if prev is None:
            seen_primary[key] = ent
            kept.append((sub_kind, inner_rel, ent, False))
        else:
            if prev.size == ent.size and _read_entry_bytes(prev) == _read_entry_bytes(ent):
                continue
            kept.append((sub_kind, inner_rel, ent, True))

    if not kept:
        kind_label = "事件 CG" if cg_mode else "立绘"
        raise ValueError(f"未在 NPA 封包中找到{kind_label}条目")

    sheets: list[Sheet] = []
    if not cg_mode:
        # Group by (character, pose_name)
        pose_groups: dict[tuple[str, str], list[tuple[str, NpaEntry, str]]] = defaultdict(list)
        for _sub_kind, inner_rel, ent, is_alt in kept:
            stem = PurePosixPath(inner_rel).stem
            char_code, pose_base, expr_code = _split_sprite_stem(stem)
            pose_name = f"{pose_base} [{ent.archive_tag.upper()}]" if is_alt else pose_base
            pose_groups[(char_code, pose_name)].append((expr_code, ent, inner_rel))

        total = len(pose_groups)
        for idx, ((char_code, pose_name), items) in enumerate(sorted(pose_groups.items()), 1):
            check(stop)
            progress(idx, total, f"构建 NPA 立绘：{pose_name}")
            items.sort(key=lambda x: x[0].lower())
            canvas_size = _probe_size(items[0][1])
            layers: list[Layer] = []
            for rank, (expr_code, ent, inner_rel) in enumerate(items):
                vpath = ent.archive.parent / ent.archive.stem / inner_rel
                asset = NpaAsset(ent, vpath, canvas_size, face_focus=True)
                layers.append(
                    Layer(
                        asset=asset,
                        name=expr_code,
                        group=("表情",),
                        x=0,
                        y=0,
                        opacity=255,
                        rank=rank,
                        match="精确",
                        visible=(rank == 0),
                    )
                )
            sheets.append(
                Sheet(
                    character=char_code,
                    name=pose_name,
                    size=canvas_size,
                    layers=layers,
                    source=items[0][1].archive.parent / pose_name,
                )
            )
    else:
        scene_groups: dict[tuple[str, str], list[tuple[str, NpaEntry, str]]] = defaultdict(list)
        for sub_kind, inner_rel, ent, is_alt in kept:
            stem = PurePosixPath(inner_rel).stem
            cat, scene_name = _split_cg_stem(sub_kind, stem)
            var_label = f"{stem} [{ent.archive_tag.upper()}]" if is_alt else stem
            scene_groups[(cat, scene_name)].append((var_label, ent, inner_rel))

        total = len(scene_groups)
        for idx, ((cat, scene_name), items) in enumerate(sorted(scene_groups.items()), 1):
            check(stop)
            progress(idx, total, f"构建 NPA 事件图：{scene_name}")
            items.sort(key=lambda x: x[0].lower())
            # Ensure all items sharing a Sheet have the same dimensions; split if different
            by_dim: dict[tuple[int, int], list[tuple[str, NpaEntry, str]]] = defaultdict(list)
            for var_label, ent, inner_rel in items:
                by_dim[_probe_size(ent)].append((var_label, ent, inner_rel))

            multi_dim = len(by_dim) > 1
            for dim, sub_items in by_dim.items():
                sname = f"{scene_name} ({dim[0]}x{dim[1]})" if multi_dim else scene_name
                layers = []
                for rank, (var_label, ent, inner_rel) in enumerate(sub_items):
                    vpath = ent.archive.parent / ent.archive.stem / inner_rel
                    asset = NpaAsset(ent, vpath, dim, face_focus=False)
                    layers.append(
                        Layer(
                            asset=asset,
                            name=var_label,
                            group=("差分",),
                            x=0,
                            y=0,
                            opacity=255,
                            rank=rank,
                            match="精确",
                            visible=(rank == 0),
                        )
                    )
                sheets.append(
                    Sheet(
                        character=cat,
                        name=sname,
                        size=dim,
                        layers=layers,
                        source=sub_items[0][1].archive.parent / sname,
                    )
                )

    log("success", f"Nitroplus NPA 已加载 {len(sheets)} 组画布")
    return sheets

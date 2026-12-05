"""Read RealLive/Siglus G00 0/1/2 streams and classify sprites vs CGs structurally."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from functools import lru_cache
import os
from pathlib import Path
import re
from struct import Struct, unpack_from

import numpy as np
from PIL import Image

from ..catalog import Layer, Sheet
from ..media import check, validate_size

REGION = Struct("<6i")
UINT = Struct("<I")
PAIR = Struct("<II")
MAX_RAW = 192 * 1024**2

POSE_STEM_RE = re.compile(r"^([A-Za-z_]*?[A-Za-z]+)(\d+)(.*)$")
base_re = re.compile(r"^(.+?)[_-]base(\d*)$", re.I)
face_re = re.compile(r"^(.+?)[_-](?:face|f\d+)([_-]?\d*)$", re.I)


def read_exact(f, n: int) -> bytes:
    data = f.read(n)
    if len(data) != n:
        raise ValueError("G00 图像不完整")
    return data


def expand(data, length: int, unit: int, minimum: int, *, prefix: bool = False):
    out = bytearray()
    p = 0
    while len(out) < length:
        if p >= len(data):
            raise ValueError("G00 压缩流过早结束")
        flags = data[p]
        p += 1
        if flags == 255 and len(out) + 8 * unit <= length:
            if p + 8 * unit > len(data):
                raise ValueError("缺少 G00 像素")
            out.extend(data[p : p + 8 * unit])
            p += 8 * unit
            continue
        for bit in range(8):
            if flags & (1 << bit):
                if p + unit > len(data):
                    raise ValueError("缺少 G00 字面值")
                out.extend(data[p : p + unit])
                p += unit
            else:
                if p + 2 > len(data):
                    raise ValueError("缺少 G00 回溯值")
                word = data[p] | (data[p + 1] << 8)
                p += 2
                distance = (word >> 4) * unit
                count = ((word & 15) + minimum) * unit
                if not 0 < distance <= len(out):
                    raise ValueError("G00 回溯越界")
                start = len(out) - distance
                pattern = out[start : start + min(distance, count)]
                out.extend(
                    (pattern * ((count + len(pattern) - 1) // len(pattern)))[:count]
                )
            if len(out) >= length:
                break
    if not prefix and len(out) != length:
        raise ValueError("G00 解压长度不符")
    return out[:length] if prefix else out


@dataclass(frozen=True)
class Info:
    path: Path
    stamp: int
    size: tuple[int, int]
    version: int
    regions: tuple
    blocks: tuple
    start: int
    packed: int
    raw: int


@dataclass(frozen=True)
class Probe:
    path: Path
    info: Info
    kind: str  # "body" | "patch" | "plate" | "other"
    box: tuple[int, int, int, int]
    n_parts: int


def inspect(path: Path) -> Info:
    st = path.stat()
    with path.open("rb") as f:
        v, w, h = unpack_from("<BHH", read_exact(f, 5))
        validate_size((w, h))
        if v not in (0, 1, 2):
            raise ValueError(f"暂不支持 G00 版本 {v}")
        regions = ()
        blocks = ()
        if v == 2:
            n = UINT.unpack(read_exact(f, 4))[0]
            if not 1 <= n <= 4096:
                raise ValueError("G00 区域数无效")
            regions = tuple(REGION.iter_unpack(read_exact(f, n * 24)))
        packed, raw = PAIR.unpack(read_exact(f, 8))
        start = f.tell()
        packed -= 8
        if (
            not 0 < raw <= MAX_RAW
            or not 0 < packed <= MAX_RAW
            or start + packed != st.st_size
        ):
            raise ValueError("G00 数据长度无效")
        if v == 0:
            if raw not in (w * h * 3, w * h * 4):
                raise ValueError("G00 RGB 长度不符")
            raw = w * h * 3
        if v == 2:
            need = 4 + 8 * len(regions)
            if raw < need:
                raise ValueError("缺少 G00 区域索引")
            prefix = expand(f.read(min(packed, 2 * need + 32)), need, 1, 2, prefix=True)
            if UINT.unpack_from(prefix)[0] != len(regions):
                raise ValueError("G00 区域索引不符")
            blocks = tuple(PAIR.iter_unpack(prefix[4:]))
            if any(
                sz and (off < need or sz < 116 or off + sz > raw) for off, sz in blocks
            ):
                raise ValueError("G00 区域越界")
    return Info(path, st.st_mtime_ns, (w, h), v, regions, blocks, start, packed, raw)


def probe(path: Path) -> Probe:
    """Classify a G00 file purely from its binary header and region bounding box."""
    info = inspect(path)
    w, h = info.size
    if w < 240 or h < 400:
        return Probe(path, info, "other", (0, 0, w, h), 0)

    if info.version in (0, 1):
        kind = "plate" if (w >= 600 and h >= 450 and w >= h) else "other"
        return Probe(path, info, kind, (0, 0, w, h), 1)

    nz = [b for b in info.blocks if b[1] > 0]
    if not nz:
        return Probe(path, info, "other", (0, 0, 0, 0), 0)

    off0 = nz[0][0]
    with path.open("rb") as f:
        f.seek(info.start)
        need = off0 + 20
        buf = expand(f.read(min(info.packed, need * 2 + 64)), need, 1, 2, prefix=True)

    btype, n_parts = unpack_from("<HH", buf, off0)
    bx, by, cw, ch = unpack_from("<4I", buf, off0 + 4)
    if btype != 1 or n_parts == 0 or cw == 0 or ch == 0:
        return Probe(path, info, "other", (0, 0, 0, 0), 0)

    block_ratio = (info.raw / max(1, len(nz))) / (w * h * 4)
    full_plate = (
        cw >= w * 0.96
        and ch >= h * 0.96
        and (n_parts <= 6 or block_ratio >= 0.85)
    )
    if full_plate:
        kind = "plate" if (w >= 600 and h >= 450 and w >= h) else "other"
        return Probe(path, info, kind, (bx, by, cw, ch), n_parts)

    if (
        h >= 420
        and by + ch >= h - 4
        and ch >= h * 0.50
        and ch >= cw * 0.78
        and cw <= w * 0.96
        and n_parts >= 10
        and block_ratio < 0.88
    ):
        return Probe(path, info, "body", (bx, by, cw, ch), n_parts)

    if cw <= w * 0.85 and ch <= h * 0.80 and n_parts >= 2 and block_ratio < 0.45:
        return Probe(path, info, "patch", (bx, by, cw, ch), n_parts)

    return Probe(path, info, "other", (bx, by, cw, ch), n_parts)


@lru_cache(maxsize=4)
def unpack(info: Info):
    if info.path.stat().st_mtime_ns != info.stamp:
        raise ValueError("资源已变更，请重新打开")
    with info.path.open("rb") as f:
        f.seek(info.start)
        packed = read_exact(f, info.packed)
    return expand(
        packed, info.raw, 3 if info.version == 0 else 1, 1 if info.version == 0 else 2
    )


def parts(info: Info, index: int, data):
    pos, size = info.blocks[index]
    if not size:
        return
    end = pos + size
    kind, n = unpack_from("<HH", data, pos)
    pos += 116
    if kind != 1:
        raise ValueError(f"不支持的 G00 区域类型 {kind}")
    ox, oy = info.regions[index][:2]
    width, height = info.size
    for _ in range(n):
        if pos + 92 > end:
            raise ValueError("缺少 G00 分片")
        x, y, _, w, h = unpack_from("<5H", data, pos)
        pos += 92
        x += ox
        y += oy
        if x < 0 or y < 0 or x + w > width or y + h > height or pos + 4 * w * h > end:
            raise ValueError("G00 分片超出画布")
        if w and h:
            yield (x, y, x + w, y + h), pos
        pos += 4 * w * h


def _u16(data) -> int:
    if len(data) < 2:
        raise ValueError("缺少 G00 调色板")
    return data[0] | (data[1] << 8)


def render(info: Info, indices):
    data = unpack(info)
    w, h = info.size
    if info.version == 0:
        return Image.frombytes("RGB", info.size, bytes(data), "raw", "BGR").convert(
            "RGBA"
        )
    if info.version == 1:
        colors = _u16(data)
        if not 1 <= colors <= 256 or len(data) != 2 + colors * 4 + w * h:
            raise ValueError("G00 调色板长度不符")
        pal = np.frombuffer(data, np.uint8, count=4 * colors, offset=2).reshape(-1, 4)
        ids = np.frombuffer(data, np.uint8, offset=2 + 4 * colors).reshape(h, w)
        if ids.max() >= colors:
            raise ValueError("G00 调色板索引越界")
        return Image.fromarray(pal[:, [2, 1, 0, 3]][ids])
    canvas = Image.new("RGBA", info.size)
    active_indices = [i for i in indices if i < len(info.blocks) and info.blocks[i][1]]
    for block_pos, i in enumerate(active_indices):
        target = canvas if block_pos == 0 else Image.new("RGBA", info.size)
        has_tiles = False
        for (x, y, r, b), pos in parts(info, i, data):
            n = (r - x) * (b - y) * 4
            tile = Image.frombytes(
                "RGBA",
                (r - x, b - y),
                bytes(memoryview(data)[pos : pos + n]),
                "raw",
                "BGRA",
            )
            target.paste(tile, (x, y))
            has_tiles = True
        if block_pos > 0 and has_tiles:
            canvas.alpha_composite(target)
    return canvas


@dataclass(frozen=True)
class G00Asset:
    info: Info
    index: int
    region_box: tuple[int, int, int, int] | None = None

    @property
    def size(self):
        return self.info.size

    @property
    def source(self):
        return (
            self.info.path if self.index < 0 else self.info.path / str(self.index + 1)
        )

    @property
    def thumb(self):
        return self.source

    def open_image(self):
        return render(
            self.info,
            (self.index,) if self.index >= 0 else range(len(self.info.blocks)),
        )

    def open_thumb(self):
        im = self.open_image()
        box = im.getchannel("A").getbbox() if self.info.version == 2 else im.getbbox()
        if box:
            im = im.crop(box)
        im.thumbnail((224, 224), Image.Resampling.LANCZOS)
        return im

    def focus_bounds(self):
        if self.region_box:
            bx, by, cw, ch = self.region_box
            if cw > 0 and ch > 0 and (cw < self.size[0] * 0.6 or ch < self.size[1] * 0.5):
                return (bx, by, bx + cw, by + ch)
        if self.index < 0:
            return None
        return self.open_image().getchannel("A").getbbox()


def _common_alpha_prefix(stems: list[str]) -> str:
    """Detect a folder-wide shared prefix (e.g. 'CG', 'CGM_', 'FG') from data, not hardcoding."""
    if len(stems) < 6:
        return ""
    counts: Counter[str] = Counter()
    for s in stems:
        u = s.upper()
        if "_" in u:
            first = u.split("_", 1)[0] + "_"
            if 2 <= len(first) <= 5:
                counts[first] += 1
        elif len(u) >= 5 and u[:2].isalpha():
            counts[u[:2]] += 1
    if not counts:
        return ""
    top, freq = counts.most_common(1)[0]
    return top if freq >= len(stems) * 0.55 else ""


def _infer_role_and_pose(stem: str, shared_prefix: str) -> tuple[str, str]:
    u = stem.upper()
    rest = u[len(shared_prefix) :] if shared_prefix and u.startswith(shared_prefix) else u
    parts_u = [t for t in rest.split("_") if t]
    if len(parts_u) >= 2:
        idx = 0
        while (
            idx < len(parts_u) - 1
            and parts_u[idx + 1][0].isalpha()
            and (
                (any(ch.isdigit() for ch in parts_u[idx]) and len(parts_u[idx]) <= 4)
                or len(parts_u[idx]) == 1
            )
        ):
            idx += 1
        token = re.match(r"^([A-Z]{1,8})", parts_u[idx])
        role = token[1] if token else parts_u[idx][:4]
    else:
        m = re.match(r"^([A-Z]{1,5})(\d+)", rest)
        role = m[1] if m else (rest[:3] or "未分类")

    # Group event/sprite series like EV_AK01_0101..0105 under EV_AK01_01 (scene) or CGKD10a under CGKD10
    m_scene = re.match(r"^([A-Za-z_]*?[A-Za-z]+\d+[_-]\d{2})\d{2}[A-Za-z]*$", stem)
    if m_scene:
        pose_key = m_scene[1].upper()
    else:
        pm = POSE_STEM_RE.match(stem)
        pose_key = (pm[1] + pm[2]).upper() if pm else stem.upper()
    return role, pose_key


def _region_anchors(info: Info):
    return {(r[0], r[1], r[4], r[5]) for r, (_, size) in zip(info.regions, info.blocks) if size}


def _build_sprite_sheets(bodies: list[Probe], patches: list[Probe]) -> list[Sheet]:
    paired_bodies: set[Path] = set()
    split_poses: dict[tuple[str, tuple[int, int]], list[Probe]] = defaultdict(list)

    for b in bodies:
        m = base_re.match(b.path.stem)
        if m:
            prefix = m[1].rstrip("_-").upper()
            split_poses[prefix, b.info.size].append(b)

    pose_faces: dict[tuple[str, tuple[int, int]], list[Probe]] = defaultdict(list)
    if split_poses:
        for p in patches:
            if p.path.stem.startswith("_"):
                continue
            fm = face_re.match(p.path.stem)
            if not fm:
                continue
            f_prefix = fm[1].rstrip("_-").upper()
            pw_c, ph_c = p.info.size
            for (pose_id, sz), b_list in split_poses.items():
                bw_c, bh_c = sz
                if (pw_c != bw_c or ph_c > bh_c or p.path.parent != b_list[0].path.parent
                        or f_prefix not in (pose_id, pose_id.removeprefix("F_"))):
                    continue
                if ph_c < bh_c:
                    anchors = _region_anchors(p.info)
                    if not anchors or any(_region_anchors(b.info) != anchors for b in b_list):
                        continue
                px, py, pw, ph = p.box
                if any(py + ph <= by + ch * 0.75 and px + pw > bx and px < bx + cw
                       for bx, by, cw, ch in (b.box for b in b_list)):
                    pose_faces[pose_id, sz].append(p)

    sheets: list[Sheet] = []
    all_body_stems = [b.path.stem for b in bodies]
    shared = _common_alpha_prefix(all_body_stems)

    for (pose_id, sz), b_list in sorted(split_poses.items()):
        # Prefer a pose's own bank over its shorter counterpart with the same suffix.
        banks = {}
        for fp in sorted(pose_faces.get((pose_id, sz), []), key=lambda p: p.path.stem.casefold()):
            fm = face_re.fullmatch(fp.path.stem)
            suffix = fp.path.stem[len(fm[1]):].lstrip("_-").casefold()
            if suffix not in banks or fm[1].upper() == pose_id:
                banks[suffix] = fp
        f_list = list(banks.values())
        for b in b_list:
            paired_bodies.add(b.path)
        role, _ = _infer_role_and_pose(b_list[0].path.stem, shared)
        b_list_sorted = sorted(b_list, key=lambda x: x.path.stem.casefold())
        layers: list[Layer] = []
        for idx, b in enumerate(b_list_sorted):
            layers.append(
                Layer(
                    G00Asset(b.info, -1, b.box),
                    b.path.stem,
                    ("服装",),
                    0,
                    0,
                    255,
                    idx,
                    "精确",
                    visible=(idx == 0),
                )
            )

        blocks = {fp: [i for i, (_, size) in enumerate(fp.info.blocks) if size] for fp in f_list}
        # Place the complete expression first. Smaller lower-face banks can be
        # switched independently, as can a single local tint or overlay.
        f_list.sort(key=lambda fp: (len(blocks[fp]) <= 1, -fp.box[2] * fp.box[3],
                                    fp.path.stem.casefold()))
        primary = f_list[0] if f_list else None
        frame_counts = Counter()
        for pack_idx, fp in enumerate(f_list):
            frames = blocks[fp]
            if not pack_idx:
                group = "表情"
            elif len(frames) == 1 and fp.box[2] * fp.box[3] < primary.box[2] * primary.box[3]:
                group = "脸红"
            elif len(frames) > 1 and fp.box[1] >= primary.box[1] + primary.box[3] * 0.30:
                group = "嘴型"
            else:
                group = "表情" if len(frames) == 1 else f"表情部件 {pack_idx + 1}"
            for bi in frames:
                frame_counts[group] += 1
                layers.append(Layer(
                    G00Asset(fp.info, bi, fp.box),
                    f"{group} {frame_counts[group]:02d}", (group,), 0, 0, 255,
                    len(layers), "精确", visible=(not pack_idx and bi == frames[0]),
                ))
        sheets.append(Sheet(role, pose_id, sz, layers, b_list_sorted[0].path))

    # 2. Group remaining self-contained cutout sprites structurally:
    # Determine per (role, prefix, canvas_size) whether digits encode expression
    # (RealLive/Siglus: CGHR<10..33><outfit/arm>, CGM_AK<10..25><pose>) or pose.
    rem_bodies = [b for b in bodies if b.path not in paired_bodies]
    rem_shared = _common_alpha_prefix([b.path.stem for b in rem_bodies])

    series_map: dict[tuple[str, str, tuple[int, int]], list[tuple[str, str, Probe]]] = defaultdict(list)
    unparsed_clusters: dict[tuple[str, str, tuple[int, int]], list[Probe]] = defaultdict(list)

    for b in rem_bodies:
        role, fallback_pose = _infer_role_and_pose(b.path.stem, rem_shared)
        pm = POSE_STEM_RE.match(b.path.stem)
        if pm:
            prefix_raw, num_str, suffix_raw = pm[1], pm[2], pm[3]
            series_map[role, prefix_raw.upper(), b.info.size].append((num_str, suffix_raw, b))
        else:
            unparsed_clusters[role, fallback_pose, b.info.size].append(b)

    pose_clusters: list[tuple[str, str, tuple[int, int], list[Probe]]] = []

    for (role, prefix_up, sz), items in sorted(series_map.items()):
        by_suf: dict[str, list[Probe]] = defaultdict(list)
        by_num: dict[str, list[Probe]] = defaultdict(list)
        for num_str, suf, b in items:
            by_suf[suf].append(b)
            by_num[num_str].append(b)

        def _box_consistency(grouped: dict[str, list[Probe]]) -> float:
            total_n = 0
            modal_hits = 0
            for lst in grouped.values():
                if len(lst) < 2:
                    continue
                top_cnt = Counter(p.box for p in lst).most_common(1)[0][1]
                modal_hits += top_cnt
                total_n += len(lst)
            return (modal_hits / total_n) if total_n else 0.0

        c_suf = _box_consistency(by_suf)
        c_num = _box_consistency(by_num)
        # When holding suffix fixed (varying number) keeps silhouette box invariant
        # more than holding number fixed, or when numbers outnumber suffixes on equal grids,
        # numbers are facial expressions and suffixes are outfit/arm poses.
        digits_are_expressions = (
            len(by_num) > 1
            and (
                c_suf > c_num + 0.05
                or (abs(c_suf - c_num) <= 0.05 and len(by_num) > len(by_suf))
            )
        )

        if digits_are_expressions:
            for suf, cluster in sorted(by_suf.items(), key=lambda kv: (kv[0] != "", kv[0].swapcase())):
                pose_name = f"{prefix_up}_{suf}" if suf else prefix_up
                cluster_sorted = sorted(cluster, key=lambda p: p.path.stem.casefold())
                pose_clusters.append((role, pose_name, sz, cluster_sorted))
        else:
            for num_str, cluster in sorted(by_num.items()):
                pose_name = f"{prefix_up}{num_str}"
                cluster_sorted = sorted(cluster, key=lambda p: p.path.stem.casefold())
                pose_clusters.append((role, pose_name, sz, cluster_sorted))

    for (role, fallback_pose, sz), cluster in sorted(unparsed_clusters.items()):
        pose_clusters.append((role, fallback_pose, sz, cluster))

    for role, pose_key, sz, cluster in pose_clusters:
        group_label = ("表情",) if len(cluster) > 1 else ("立绘",)
        # Tight face focus box so portraits.face_preview (1.68x framing) crops cleanly around the head
        bx, by, cw, ch = cluster[0].box
        head_box = (
            bx + round(cw * 0.26),
            by + round(ch * 0.13),
            max(44, round(cw * 0.48)),
            max(44, round(ch * 0.28)),
        )
        layers = [
            Layer(
                G00Asset(b.info, -1, head_box if len(cluster) > 1 else b.box),
                b.path.stem,
                group_label,
                0,
                0,
                255,
                i,
                "精确",
                visible=(i == 0),
            )
            for i, b in enumerate(cluster)
        ]
        sheets.append(Sheet(role, pose_key, sz, layers, cluster[0].path))

    return sheets


def _build_cg_sheets(plates: list[Probe], patches: list[Probe]) -> list[Sheet]:
    # Filter out plain stage backgrounds if non-BG event CGs exist
    non_bg = [
        p
        for p in plates
        if not re.match(r"^(?:bg\d|b_bg|_)", p.path.stem, re.I)
    ]
    active_plates = non_bg or [p for p in plates if not p.path.stem.startswith("_")]
    if not active_plates:
        active_plates = plates

    shared = _common_alpha_prefix([p.path.stem for p in active_plates])
    clusters: dict[tuple[str, str, tuple[int, int]], list[Probe]] = defaultdict(list)
    for p in active_plates:
        role, cg_key = _infer_role_and_pose(p.path.stem, shared)
        clusters[role, cg_key, p.info.size].append(p)

    # Index small overlay patches by their stem prefix and canvas size for CG diff compositing
    patches_by_size: dict[tuple[int, int], list[Probe]] = defaultdict(list)
    for pt in patches:
        if not pt.path.stem.startswith("_"):
            patches_by_size[pt.info.size].append(pt)

    sheets: list[Sheet] = []
    for (role, cg_key, sz), base_list in sorted(clusters.items()):
        layers: list[Layer] = []
        base_group = ("CG 底图",) if len(base_list) > 1 else ("CG",)
        for i, b in enumerate(base_list):
            layers.append(
                Layer(
                    G00Asset(b.info, -1, None),
                    b.path.stem,
                    base_group,
                    0,
                    0,
                    255,
                    i,
                    "精确",
                    visible=(i == 0),
                )
            )
        # Attach matching v2 diff patches (e.g. ev_zsd01_0101 on ev_zsd01_0100)
        key_low = cg_key.lower()
        diffs = [
            pt
            for pt in patches_by_size.get(sz, ())
            if pt.path.stem.lower().startswith(key_low)
        ]
        for j, d in enumerate(diffs):
            layers.append(
                Layer(
                    G00Asset(d.info, -1, d.box),
                    d.path.stem,
                    ("表情",),
                    0,
                    0,
                    255,
                    len(base_list) + j,
                    "精确",
                    visible=False,
                )
            )
        sheets.append(Sheet(role, cg_key, sz, layers, base_list[0].path))

    return sheets


def library(job, stop, log, progress):
    asset_mode = getattr(job, "asset_mode", "sprite")
    containers = job.containers
    explicit_single = len(containers) == 1 and job.root.is_file()
    chosen_body = None
    if explicit_single and asset_mode == "sprite":
        selected = containers[0]
        spec = base_re.fullmatch(selected.stem)
        if spec:
            prefix = spec[1].casefold()
            face_prefixes = {prefix, prefix.removeprefix("f_")}
            siblings = []
            for p in selected.parent.iterdir():
                check(stop)
                if p.suffix.lower() != ".g00" or p.is_symlink() or not p.is_file():
                    continue
                body = base_re.fullmatch(p.stem)
                face = face_re.fullmatch(p.stem)
                if (body and body[1].casefold() == prefix) or (face and face[1].casefold() in face_prefixes):
                    siblings.append(p)
            if len(siblings) > 1:
                containers = sorted(siblings)
                chosen_body, explicit_single = selected, False

    bodies: list[Probe] = []
    patches: list[Probe] = []
    plates: list[Probe] = []
    fallback: list[Probe] = []
    failed = 0
    total = len(containers)

    for n, p in enumerate(containers, 1):
        if n % 32 == 0 or n == 1 or n == total:
            check(stop)
            progress(n, total, "正在扫描 G00 图像结构")
        if not explicit_single and p.stem.startswith("_"):
            continue
        try:
            pr = probe(p)
        except (OSError, ValueError) as e:
            failed += 1
            if failed <= 10:
                log("warn", f"{p.name}：{e}")
            continue
        # A named base can reach the canvas edges, even when it has few tiles.
        tiled = pr.info.version == 2 and pr.n_parts > 0
        if pr.kind == "body" or (tiled and base_re.fullmatch(p.stem)):
            bodies.append(pr)
        elif pr.kind == "patch" or (tiled and pr.n_parts == 1 and face_re.fullmatch(p.stem)
                                    and pr.box[2] <= pr.info.size[0] * 0.85
                                    and pr.box[3] <= pr.info.size[1] * 0.80):
            patches.append(pr)
        elif pr.kind == "plate":
            plates.append(pr)
        elif explicit_single:
            fallback.append(pr)

    if explicit_single and not (bodies or plates):
        all_items = bodies + patches + plates + fallback
        if all_items:
            pr = all_items[0]
            a = G00Asset(pr.info, -1, pr.box)
            return [
                Sheet(
                    pr.path.parent.name,
                    pr.path.stem,
                    pr.info.size,
                    [Layer(a, pr.path.stem, ("图像",), 0, 0, 255, 0, "精确")],
                    pr.path,
                )
            ]

    if asset_mode == "cg":
        sheets = _build_cg_sheets(plates, patches)
        if not sheets and bodies:
            log("warn", "未找到全屏 CG，已回退显示立绘")
            sheets = _build_sprite_sheets(bodies, patches)
    else:
        sheets = _build_sprite_sheets(bodies, patches)
        if not sheets and plates:
            log("warn", "该目录未检出透明立绘，已回退显示全屏 CG")
            sheets = _build_cg_sheets(plates, patches)

    if not sheets:
        raise ValueError("该目录中没有可读取的 G00 立绘或 CG")

    if chosen_body is not None:
        for sheet in sheets:
            if any(l.group == ("服装",) and l.asset.info.path == chosen_body for l in sheet.layers):
                sheet.layers = [
                    replace(l, visible=l.asset.info.path == chosen_body) if l.group == ("服装",) else l
                    for l in sheet.layers
                ]
                return [sheet]
        raise ValueError(f"未能读取所选立绘：{chosen_body.name}")

    mode_label = "CG" if asset_mode == "cg" else "立绘"
    log("success", f"G00（{mode_label}）：已整理 {len(sheets)} 个画布")
    return sheets

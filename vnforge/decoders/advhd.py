"""Read AdvHD portrait and Event CG PNA banks in place. PNA stores layers from front to back."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import re
from struct import Struct

from PIL import Image

from ..catalog import Layer, Sheet
from ..media import check, validate_size

PAIR = Struct("<II")
HEADER = Struct("<4s4I")
ROW = Struct("<7idI")
PORTRAIT = re.compile(r"([A-Z])([^\x00-\x7f].*?)([A-Z]*)_(\d+)([A-Z]*)", re.IGNORECASE)


@dataclass(frozen=True)
class Member:
    path: Path
    name: str
    start: int
    length: int
    stamp: int

    @property
    def source(self):
        return self.path / self.name if self.start else self.path


def loose(path: Path) -> Member:
    st = path.stat()
    return Member(path, path.name, 0, st.st_size, st.st_mtime_ns)


def _iter_arc_entries(path: Path, stop):
    st = path.stat()
    with path.open("rb") as f:
        buf = f.read(8)
        if len(buf) != 8:
            return
        count, length = PAIR.unpack(buf)
        base = 8 + length
        if not (
            0 < count <= 100_000
            and 10 * count <= length <= 32 << 20
            and base <= st.st_size
        ):
            return
        index = f.read(length)
        pos = 0
        parsed = []
        for _ in range(count):
            check(stop)
            if pos + 10 > len(index):
                return
            size, offset = PAIR.unpack_from(index, pos)
            pos += 8
            end = pos
            while end + 1 < len(index) and index[end : end + 2] != b"\0\0":
                end += 2
            if end + 2 > len(index) or base + offset + size > st.st_size:
                return
            try:
                name = index[pos:end].decode("utf-16-le")
            except UnicodeDecodeError:
                return
            pos = end + 2
            parsed.append((name, base + offset, size, st.st_mtime_ns))
        if pos != length:
            return
        for name, start, size, stamp in parsed:
            yield f, name, start, size, stamp


def portraits(path: Path, stop) -> tuple[Member, ...]:
    """Probe the UTF-16 ARC index for standing portrait PNA banks."""
    entries = []
    for f, name, start, size, stamp in _iter_arc_entries(path, stop) or ():
        if name.lower().endswith(".pna") and PORTRAIT.fullmatch(name[:-4]):
            f.seek(start)
            if f.read(4) == b"PNAP":
                entries.append(Member(path, name, start, size, stamp))
    return tuple(entries)


def event_cgs(paths: list[Path] | tuple[Path, ...], stop) -> tuple[Member, ...]:
    """Probe AdvHD Chip*.arc / Event*.arc / Graphic.arc for landscape Event CG PNA banks."""
    candidates: list[tuple[str, Member]] = []
    for path in paths:
        check(stop)
        if path.name.lower().startswith(
            ("sys", "bgm", "voice", "se", "script", "effect", "font", "rio")
        ):
            continue
        for f, name, start, size, stamp in _iter_arc_entries(path, stop) or ():
            low = name.lower()
            if not low.endswith(".pna") or size < HEADER.size:
                continue
            stem = name[:-4]
            if PORTRAIT.fullmatch(stem) or low.startswith(("sys_", "efmsk", "mask", "bg_")):
                continue
            f.seek(start)
            hdr = f.read(HEADER.size)
            if len(hdr) != HEADER.size:
                continue
            magic, _, w, h, count = HEADER.unpack(hdr)
            if magic == b"PNAP" and 0 < count <= 32000 and w >= 640 and h >= 480 and w >= h:
                candidates.append((stem.upper(), Member(path, name, start, size, stamp)))

    if not candidates:
        return ()

    # AdvHD ships paired *L.pna (2560x1440) and *S.pna (1280x720); keep *L when present
    upper_stems = {s for s, _ in candidates}
    seen: set[str] = set()
    filtered: list[Member] = []
    for stem_u, member in candidates:
        if stem_u.endswith("S") and (stem_u[:-1] + "L") in upper_stems:
            continue
        if stem_u in seen:
            continue
        seen.add(stem_u)
        filtered.append(member)
    return tuple(filtered)


@dataclass(frozen=True)
class PnaAsset:
    member: Member
    index: int
    offset: int
    length: int
    size: tuple[int, int]

    @property
    def source(self):
        return self.member.source / f"图层 {self.index}.png"

    @property
    def thumb(self):
        return self.source

    def read_png(self, stream):
        stream.seek(self.offset)
        data = BytesIO(stream.read(self.length))
        with Image.open(data, formats=("PNG",)) as im:
            if im.size != self.size:
                raise ValueError("PNA 图层尺寸与 PNG 不一致")
            return im.convert("RGBA")

    def open_image(self):
        if self.member.path.stat().st_mtime_ns != self.member.stamp:
            raise ValueError("立绘文件已变更，请重新打开")
        with self.member.path.open("rb") as f:
            im = self.read_png(f)
        # AdvHD stores premultiplied channels inside ordinary RGBA PNGs.
        return Image.frombytes("RGBa", im.size, im.tobytes()).convert("RGBA")

    def open_thumb(self):
        im = self.open_image()
        im.thumbnail((224, 224), Image.Resampling.LANCZOS)
        return im


def _infer_cg_role(stem: str) -> str:
    tokens = [t for t in stem.upper().split("_") if t]
    if tokens:
        m = re.match(r"^([A-Z]{2,10})", tokens[0])
        if m:
            return m[1]
    return stem[:4].upper() or "CG"


def _build_cg_sheet(member: Member, w: int, h: int, records, groups) -> Sheet:
    title = Path(member.name).stem
    role = _infer_cg_role(title)

    # Identify folders containing full-canvas base frames vs localized expression/diff patches
    base_groups = set()
    patch_groups = []
    for g, assets in groups.items():
        if any(a.size[0] >= w * 0.85 and a.size[1] >= h * 0.85 for a in assets):
            base_groups.add(g)
        else:
            patch_groups.append(g)

    if not base_groups and groups:
        # Fallback: largest-area folder is the base
        largest = max(
            groups,
            key=lambda g: max(a.size[0] * a.size[1] for a in groups[g]),
        )
        base_groups.add(largest)
        patch_groups = [g for g in groups if g != largest]

    # Name multiple character face folders distinctly so each character's expression switches independently
    patch_labels: dict[tuple, str] = {}
    multi_patch = len(patch_groups) > 1
    for idx, pg in enumerate(patch_groups, 1):
        patch_labels[pg] = f"表情 {idx}" if multi_patch else "表情"

    layers: list[Layer] = []
    counts: dict[str, int] = defaultdict(int)
    seen_visible_group: set[str] = set()

    for group, asset, x, y, opacity in reversed(records):
        if group in base_groups:
            label = "CG 底图" if sum(len(groups[bg]) for bg in base_groups) > 1 else "CG"
        elif group in patch_labels:
            label = patch_labels[group]
        else:
            label = "叠加"
        counts[label] += 1
        visible = label not in seen_visible_group and label != "叠加"
        if visible:
            seen_visible_group.add(label)
        name = f"{label} {counts[label]:02d}"
        layers.append(
            Layer(
                asset,
                name,
                (label,),
                x,
                y,
                opacity,
                len(layers),
                "原始坐标",
                visible,
            )
        )
    return Sheet(role, title, (w, h), layers, member.source)


def read_sheet(member: Member, stop, cg_mode: bool = False) -> Sheet:
    with member.path.open("rb") as f:
        f.seek(member.start)
        header = f.read(HEADER.size)
        if len(header) != HEADER.size or member.length < HEADER.size:
            raise ValueError("PNA 文件头不完整")
        magic, _, w, h, count = HEADER.unpack(header)
        validate_size((w, h))
        first = HEADER.size + count * ROW.size
        if magic != b"PNAP" or not 0 < count <= 32000 or first > member.length:
            raise ValueError("无法读取 PNA 图层表")
        rows = f.read(count * ROW.size)
        if len(rows) != count * ROW.size:
            raise ValueError("PNA 图层表不完整")
        stack, records, groups = [], [], defaultdict(list)
        for seq, (kind, index, x, y, lw, lh, blend, alpha, length) in enumerate(
            ROW.iter_unpack(rows)
        ):
            check(stop)
            if kind == 1 and not length:
                stack.append(seq)
            elif kind == 2 and not length and stack:
                stack.pop()
            elif (kind, index, x, y, lw, lh, blend, alpha, length) == (0, -1, 0, 0, 0, 0, 0, 1.0, 0):
                continue
            elif kind == 0 and 0 < length <= 256 << 20:
                validate_size((lw, lh))
                if first + length > member.length or blend != 0 or not 0 <= alpha <= 1:
                    raise ValueError("PNA 图层数据或混合模式不受支持")
                group = tuple(stack)
                asset = PnaAsset(member, index, member.start + first, length, (lw, lh))
                groups[group].append(asset)
                records.append((group, asset, x, y, round(alpha * 255)))
                first += length
            else:
                raise ValueError("PNA 图层记录无效")
        if stack or not records or first != member.length:
            raise ValueError("PNA 图层组或图像数据不完整")

        is_landscape_cg = cg_mode or (
            w >= 640 and h >= 480 and w >= h and not PORTRAIT.fullmatch(Path(member.name).stem)
        )
        if is_landscape_cg:
            return _build_cg_sheet(member, w, h, records, groups)

        bodies = [g for g in groups if len(g) == 2]
        faces = max(
            (g for g in groups if len(g) == 1),
            key=lambda g: len(groups[g]),
            default=None,
        )
        if not bodies and faces is not None:
            bodies, faces = [faces], None
        if not bodies and () in groups:
            bodies = [()]
        if not bodies:
            raise ValueError("没有识别出可组合的身体图层组")
        accents = set()
        if faces is not None:
            for asset in reversed(groups[faces]):
                check(stop)
                with asset.read_png(f) as im:
                    if im.getchannel("A").getextrema()[1] == 255:
                        break
                accents.add(asset.index)

    match = PORTRAIT.fullmatch(Path(member.name).stem)
    title = Path(member.name).stem
    role = match[2] if match else title
    default_body = groups[bodies[-2] if len(bodies) > 1 else bodies[0]][-1]
    layers, counts = [], defaultdict(int)
    for group, asset, x, y, opacity in reversed(records):
        visible = False
        if group in bodies:
            label = "服装" if faces is not None else "造型"
            visible = asset == default_body
        elif group == faces:
            label = "面部叠加" if asset.index in accents else "表情"
            visible = label == "表情" and counts[label] == 0
        else:
            label = "背景" if not group else "饰品"
        counts[label] += 1
        name = f"{label} {counts[label]:02d}"
        layers.append(
            Layer(
                asset, name, (label,), x, y, opacity, len(layers), "原始坐标", visible
            )
        )
    return Sheet(role, title, (w, h), layers, member.source)


def library(job, stop, log, progress):
    cg_mode = getattr(job, "asset_mode", "sprite") == "cg"
    sheets = []
    for n, member in enumerate(job.containers, 1):
        check(stop)
        try:
            sheets.append(read_sheet(member, stop, cg_mode=cg_mode))
        except (ValueError, OSError) as exc:
            log("warn", f"{member.name}：{exc}")
        progress(n, len(job.containers), "正在读取 PNA 图层与坐标")
    if not sheets:
        raise ValueError("没有读到可拼装的 PNA 图像，详见日志。")

    def order(sheet):
        m = PORTRAIT.fullmatch(sheet.name)
        return (
            (sheet.character, m[3], int(m[4]), m[5] != "M", m[5])
            if m
            else (sheet.character, sheet.name)
        )

    kind_text = "CG" if cg_mode else "立绘"
    log("success", f"已读取 {len(sheets)} 个 PNA {kind_text}画布")
    return sorted(sheets, key=order)

from __future__ import annotations

from collections import defaultdict
import csv
from dataclasses import dataclass
import hashlib
from pathlib import Path, PurePosixPath
import re

from .media import Asset, validate_size

HEX = re.compile(r"(?:[a-f0-9]{16}|[a-f0-9]{32}|[a-f0-9]{40}|[a-f0-9]{64})", re.I)
LAYER_FILE = re.compile(r"(.+?)[_+.#-](\d+)$")
PATH_REF = re.compile(
    r"""[^\s"'<>:=|,;[\]{}]{1,384}\.(?:tlg|png|webp|jpe?g|bmp|psd|pimg|txt)(?!\w)""",
    re.I,
)
SCRIPT_NAME = re.compile(
    r"""(?:\b(?:filename|storage|image|target)["']?\s*(?:=>|=|:)\s*["']?)([^"'#\s,;\]]{1,200})""",
    re.I,
)


def path_name(value) -> str:
    return PurePosixPath(str(value).replace("\\", "/")).name


def hash_token(name: str) -> str:
    m = re.fullmatch(
        r"([a-f0-9]{64}|[a-f0-9]{40}|[a-f0-9]{32}|[a-f0-9]{16})(?:\.[^/\\]+)?",
        name,
        re.I,
    )
    return m[1].upper() if m else ""


class Names:
    def __init__(self):
        self.mapping: dict[str, set[str]] = defaultdict(set)
        self.paths: dict[str, set[str]] = defaultdict(set)
        self.stems: set[str] = set()
        self.seeds: set[str] = set()

    def pair(self, a: str, b: str) -> None:
        a, b = a.strip(" \t\"'"), b.strip(" \t\"'")
        if not HEX.fullmatch(a):
            a, b = b, a
        if HEX.fullmatch(a) and b and not hash_token(path_name(b)):
            self.mapping[a.upper()].add(b.replace("\\", "/"))

    def read(self, text: str, source: Path | None = None) -> None:
        if source and source.name.casefold() == "universal.log":
            self.seeds.update(
                v.strip() for v in re.findall(r"Hash Seed:[ \t]*([^\r\n]{1,200})", text)
            )
        for line in text.splitlines():
            line = line.strip()
            if not line or len(line) > 65536:
                continue
            if "##YSig##" in line:
                fields = line.split("##YSig##")
                if len(fields) >= 4:
                    self.pair(*fields[:2])
                    self.pair(*fields[2:4])
                elif len(fields) == 2:
                    self.pair(*fields)
            elif "\t" in line:
                cols = [c.strip() for c in line.split("\t")]
                if len(cols) == 2:
                    self.pair(cols[0], cols[1])
                elif len(cols) >= 3 and not cols[0].lower().startswith("sourcepath"):
                    # SourcePath \t DirectoryHash \t FileHash
                    src_path = cols[0].replace("\\", "/")
                    parent_dir = PurePosixPath(src_path).parent.as_posix().strip("/")
                    if HEX.fullmatch(cols[1]) and parent_dir and parent_dir != ".":
                        self.pair(cols[1], parent_dir)
                    if HEX.fullmatch(cols[2]):
                        self.pair(cols[2], src_path)
            else:
                m = re.fullmatch(
                    r"""["']?([A-Fa-f0-9]{16}|[A-Fa-f0-9]{32}|[A-Fa-f0-9]{40}|[A-Fa-f0-9]{64})["']?\s*(?:=>|[:,=])\s*(.+?)[,;]?""",
                    line,
                )
                if m:
                    self.pair(m[1], m[2])
            self.stems.update(path_name(v) for v in SCRIPT_NAME.findall(line))
            for match in PATH_REF.finditer(line) if "." in line else ():
                p = match[0].replace("\\", "/")
                self.paths[path_name(p).casefold()].add(p)

    def verify_scripts(self, files, tables, check) -> int:
        targets = {hash_token(f.name) for f in files if hash_token(f.name)}
        if not self.seeds or not targets:
            return 0
        count = 0
        ids = {r.id for t in tables for r in t.rows}

        def candidates():
            for values in self.paths.values():
                for p in values:
                    yield path_name(p)
            for base in self.stems:
                if Path(base).suffix:
                    yield base
                    continue
                for ext in (".tlg", ".txt", ".png"):
                    yield base + ext
                for id_ in ids:
                    for sep in ("_", "+"):
                        yield f"{base}{sep}{id_}.tlg"

        for i, name in enumerate(candidates()):
            if i % 1024 == 0:
                check()
            for seed in self.seeds:
                digest = (
                    hashlib.blake2s((name + seed).encode("utf-16-le"))
                    .hexdigest()
                    .upper()
                )
                if digest in targets:
                    self.pair(digest, name)
                    targets.remove(digest)
                    count += 1
            if not targets:
                break
        return count

    def get(self, part: str) -> str:
        values = self.mapping.get(hash_token(part), ())
        return next(iter(values)) if len(values) == 1 else part

    def character(self, root: Path, folder: Path, sources: list[Path]) -> str:
        parts = folder.relative_to(root).parts or (root.name,)
        original = "/".join(self.get(p).strip("/") for p in parts).strip("/")
        if not hash_token(parts[-1]) or self.get(parts[-1]) != parts[-1]:
            return original
        parents = set()
        for f in sources:
            mapped = self.get(f.name)
            if "/" not in mapped:
                continue
            parent = PurePosixPath(mapped).parent.as_posix().strip("/")
            if parent and parent != ".":
                parents.add(tuple(parent.split("/")))
        if parents:
            common = []
            for elements in zip(*parents):
                if len(set(elements)) != 1:
                    break
                common.append(elements[0])
            if (
                common
                and common[-1].casefold()
                not in {
                    "fgimage",
                    "data",
                    "images",
                    "chara",
                    "character",
                    root.name.casefold(),
                }
                and not hash_token(common[-1])
            ):
                return "/".join(common)
        return original

    def file(self, f: Path) -> str:
        name = path_name(self.get(f.name))
        if not Path(name).suffix and not hash_token(name):
            found = {
                path_name(p)
                for ext in ("tlg", "png", "txt", "bmp", "webp", "jpg")
                for p in self.paths.get((name + "." + ext).casefold(), ())
            }
            if len(found) == 1:
                name = found.pop()
        return name


@dataclass(frozen=True)
class Row:
    id: str
    name: str
    x: int
    y: int
    size: tuple[int, int]
    group: tuple[str, ...]
    opacity: int
    visible: bool
    rank: int


@dataclass
class Table:
    file: Path
    size: tuple[int, int]
    rows: list[Row]


GUIDE_LAYER_NAMES = {
    "顔表示",
    "顔領域",
    "顔枠",
    "顔位置",
    "目パチ領域",
    "口パク領域",
    "face_rect",
    "背景",
    "用紙",
}


def parse_sinfo(folder: Path, stem: str) -> tuple[set[str], set[str], set[str]]:
    """Parse optional KiriKiri <stem>_info.txt (dress/face layer role table)."""
    from .media import decode

    info_path = folder / f"{stem}_info.txt"
    if not info_path.is_file():
        return set(), set(), set()
    try:
        raw_text = decode(info_path.read_bytes())
    except OSError:
        return set(), set(), set()
    if not raw_text:
        return set(), set(), set()

    dresses: set[str] = set()
    face_groups: dict[str, list[str]] = defaultdict(list)
    for line in raw_text.splitlines():
        cols = [c.strip() for c in line.split("\t") if c.strip()]
        if len(cols) < 4:
            continue
        kind = cols[0].lower()
        if kind == "dress":
            dresses.add(cols[-1])
        elif kind == "face":
            face_groups[cols[1]].append(cols[-1])

    primary_faces: set[str] = set()
    overlay_faces: set[str] = set()
    for layers in face_groups.values():
        if len(layers) == 1:
            primary_faces.add(layers[0])
    for layers in face_groups.values():
        if len(layers) >= 2:
            if not any(l in primary_faces for l in layers):
                primary_faces.add(layers[0])
            for l in layers:
                if l not in primary_faces:
                    overlay_faces.add(l)
    return dresses, primary_faces, overlay_faces


def _is_solid_paper_layer(asset: Asset, canvas_size: tuple[int, int], layer_size: tuple[int, int]) -> bool:
    """Detect leftover full-canvas solid drafting-paper layers (e.g. white PSD background)."""
    cw, ch = canvas_size
    lw, lh = layer_size
    if lw < cw * 0.85 or lh < ch * 0.85:
        return False
    try:
        with asset.open_image() as im:
            w, h = im.size
            if w < 16 or h < 16:
                return False
            corners = [
                im.getpixel((0, 0)),
                im.getpixel((w - 1, 0)),
                im.getpixel((0, h - 1)),
                im.getpixel((w - 1, h - 1)),
                im.getpixel((w // 2, 2)),
                im.getpixel((w // 2, h - 3)),
            ]
            if any(px[3] < 250 for px in corners):
                return False
            r0, g0, b0, _ = corners[0]
            return all(
                abs(px[0] - r0) <= 6 and abs(px[1] - g0) <= 6 and abs(px[2] - b0) <= 6
                for px in corners[1:]
            )
    except Exception:
        return False


def parse_table(f: Path, s: str) -> Table:
    lines = s.lstrip().splitlines()
    fields = next(csv.reader([lines[0].lstrip("#")], delimiter="\t"))
    if not {"layer_type", "name", "width", "height", "left", "top", "layer_id"} <= set(
        fields
    ):
        raise ValueError("坐标表缺少必要列")
    records = list(csv.DictReader(lines[1:], fieldnames=fields, delimiter="\t"))

    def n(r, k, d=0):
        return int(r.get(k) or d)

    stem = re.sub(r"_\d+$", "", f.stem)
    sinfo_dress, sinfo_face, sinfo_overlay = parse_sinfo(f.parent, stem)
    has_sinfo = bool(sinfo_dress or sinfo_face or sinfo_overlay)

    groups = {r["layer_id"]: r for r in records if r["layer_type"] in {"1", "2"}}
    face_slots = {
        (n(r, "left"), n(r, "top"), n(r, "width"), n(r, "height"))
        for r in records
        if r["layer_type"] == "0"
        and not r.get("group_layer_id")
        and (
            (r.get("name") or "").strip() in {"ベース表情", "基本表情", "表情"}
            or (r.get("name") or "").strip() in sinfo_face
        )
    }
    max_body_area = max(
        (
            n(r, "width") * n(r, "height")
            for r in records
            if r["layer_type"] == "0"
            and (r.get("name") or "").strip() not in GUIDE_LAYER_NAMES
        ),
        default=1,
    )

    def inferred_group(r, x, y, w, h):
        raw_name = (r.get("name") or "").strip()
        if raw_name in sinfo_overlay:
            return ("面部叠加",)
        if raw_name in sinfo_face:
            return ("表情",)
        if raw_name in sinfo_dress:
            return ("身体 / 服装",)

        blend_type = n(r, "type", 13)
        for fx, fy, fw, fh in face_slots:
            inter = max(0, min(x + w, fx + fw) - max(x, fx)) * max(
                0, min(y + h, fy + fh) - max(y, fy)
            )
            if inter:
                iou = inter / (w * h + fw * fh - inter)
                if iou >= 0.55 and blend_type == 13:
                    return ("表情",)
                if w * h <= max_body_area * 0.12 and (blend_type != 13 or inter / (w * h) >= 0.25):
                    return ("面部叠加",)
        if blend_type != 13 and w * h <= max_body_area * 0.15:
            return ("面部叠加",)
        return ("身体 / 服装",)

    canvas, rows = None, []
    for i, r in enumerate(records):
        size = n(r, "width"), n(r, "height")
        if not r["layer_type"] and all(size):
            canvas = size
            continue
        if r["layer_type"] != "0" or min(size) < 1:
            continue
        raw_name = (r.get("name") or "").strip()
        if not r.get("group_layer_id"):
            if raw_name in GUIDE_LAYER_NAMES:
                continue
            if has_sinfo and raw_name and raw_name not in (sinfo_dress | sinfo_face | sinfo_overlay):
                continue
        names, seen = [], set()
        parent = r.get("group_layer_id")
        while parent in groups and parent not in seen:
            seen.add(parent)
            gr = groups[parent]
            names.append(gr["name"] or parent)
            parent = gr.get("group_layer_id")
        grp = tuple(reversed(names)) or inferred_group(r, n(r, "left"), n(r, "top"), *size)
        vis = False if grp == ("面部叠加",) else (n(r, "visible", 1) != 0)
        rows.append(
            Row(
                r["layer_id"],
                raw_name or r["layer_id"],
                n(r, "left"),
                n(r, "top"),
                size,
                grp,
                max(0, min(255, n(r, "opacity", 255))),
                vis,
                -i,
            )
        )
    if not rows:
        raise ValueError("坐标表没有图像图层")
    if not canvas:
        canvas = (
            max(r.x + r.size[0] for r in rows),
            max(r.y + r.size[1] for r in rows),
        )
    validate_size(canvas)
    return Table(f, canvas, rows)


@dataclass(frozen=True)
class Layer:
    asset: Asset
    name: str
    group: tuple[str, ...]
    x: int
    y: int
    opacity: int
    rank: int
    match: str
    visible: bool = True
    replace: bool = False


@dataclass(frozen=True)
class VariantEntry:
    outfit: str
    scale: str
    sheet: Sheet


@dataclass
class Sheet:
    character: str
    name: str
    size: tuple[int, int]
    layers: list[Layer]  # bottom to top, stable within a candidate set
    source: Path | None = None
    variants: tuple[VariantEntry, ...] = ()

    def defaults(self) -> list[int]:
        out, used = [], set()
        for i, l in enumerate(self.layers):
            if l.group not in used and l.visible:
                used.add(l.group)
                out.append(i)
        for group, preferred in (
            (("身体 / 服装",), {"制服", "服", "スーツ", "着物"}),
            (("表情",), {"ベース表情", "基本表情", "表情"}),
        ):
            if group in used:
                continue
            candidates = [i for i, l in enumerate(self.layers) if l.group == group]
            if candidates:
                out.append(
                    next(
                        (i for i in candidates if self.layers[i].name in preferred),
                        candidates[0],
                    )
                )
        return sorted(out) or [0]


def catalog(root: Path, assets: list[Asset], tables: list[Table], names: Names, check, log):
    by_dir, by_table = defaultdict(list), defaultdict(list)
    for a in assets:
        by_dir[a.source.parent].append(a)
    for t in tables:
        by_table[t.file.parent].append(t)
    sheets: list[Sheet] = []
    for folder, images in sorted(by_dir.items()):
        check()
        images.sort(key=lambda a: a.source.name)
        local = sorted(by_table[folder], key=lambda t: t.file.name)
        character = names.character(
            root, folder, [a.source for a in images] + [t.file for t in local]
        )
        exact = defaultdict(list)
        assigned, used = set(), set()
        for a in images:
            filename = names.file(a.source)
            base = Path(filename).stem
            m = LAYER_FILE.fullmatch(base)
            if not m and not base.isdigit():
                continue
            prefix, ident = (m[1], int(m[2])) if m else ("", int(base))
            choices = []
            for t in local:
                tname = names.file(t.file)
                known = not hash_token(tname)
                if (
                    prefix
                    and known
                    and Path(tname).stem.casefold() != prefix.casefold()
                ):
                    continue
                for r in t.rows:
                    if r.id.isdigit() and int(r.id) == ident and r.size == a.size:
                        choices.append((t, r, bool(known and prefix)))
            strong = [c for c in choices if c[2]]
            if strong:
                choices = strong
            if len(choices) == 1:
                t, r, _ = choices[0]
                exact[t.file, r.id].append(a)
        for key, hits in list(exact.items()):
            if len(hits) > 1:
                del exact[key]
            else:
                assigned.add(hits[0])
        loose = defaultdict(list)
        for a in images:
            if a not in assigned:
                loose[a.size].append(a)
        # Identify full-res master tables so downscaled mipmaps (<stem>_0.txt) are deduplicated
        master_ids: dict[str, tuple[int, tuple[str, ...]]] = {}
        for t in local:
            t_stem = Path(names.file(t.file)).stem
            if not hash_token(t_stem) and not re.search(r"_\d+$", t_stem):
                master_ids[t_stem.casefold()] = (
                    t.size[0] * t.size[1],
                    tuple(r.id for r in t.rows),
                )

        for t in local:
            check()
            layers, seen = [], set()
            for r in sorted(t.rows, key=lambda r: r.rank):
                hits = exact[t.file, r.id]
                for a in hits or loose[r.size]:
                    sig = a, r.group, r.x, r.y, r.opacity
                    if sig in seen:
                        continue
                    seen.add(sig)
                    used.add(a)
                    label = names.file(a.source)
                    if hash_token(label):
                        label = hash_token(label)
                    layers.append(
                        Layer(
                            a,
                            r.name if hits else label,
                            r.group,
                            r.x,
                            r.y,
                            r.opacity,
                            r.rank,
                            "精确" if hits else "尺寸候选",
                            r.visible,
                        )
                    )
            if len(layers) > 1:
                body_layers = [l for l in layers if l.group == ("身体 / 服装",)]
                if len(body_layers) > 1 and _is_solid_paper_layer(
                    body_layers[0].asset, t.size, body_layers[0].asset.size
                ):
                    layers.remove(body_layers[0])
            if layers:
                name = names.file(t.file)
                sheet_stem = hash_token(name) or Path(name).stem
                m_mip = re.fullmatch(r"(.+)_\d+", sheet_stem)
                if m_mip and not hash_token(sheet_stem):
                    base_info = master_ids.get(m_mip[1].casefold())
                    if (
                        base_info
                        and t.size[0] * t.size[1] < base_info[0]
                        and tuple(r.id for r in t.rows) == base_info[1]
                    ):
                        continue
                sheets.append(
                    Sheet(
                        character,
                        sheet_stem,
                        t.size,
                        layers,
                        t.file,
                    )
                )
            else:
                log("warn", f"{t.file.name[:24]}：坐标表未匹配到任何图像")
        table_stems = {
            Path(names.file(t.file)).stem.casefold()
            for t in local
            if not hash_token(names.file(t.file))
        }
        for a in images:
            if a in used:
                continue
            name = names.file(a.source)
            m_part = LAYER_FILE.fullmatch(Path(name).stem)
            if m_part and m_part[1].casefold() in table_stems:
                continue
            name = hash_token(name) or name
            sheets.append(
                Sheet(
                    character,
                    name,
                    a.size,
                    [Layer(a, name, ("原图",), 0, 0, 255, 0, "原图")],
                    a.source,
                )
            )
    return sheets

"""Pure-Python decoder for Escude ESC-ARC2 (.bin) archives and LSF + PNG layered sprites/CGs."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path, PureWindowsPath
import re
from struct import unpack, unpack_from

from PIL import Image

from ..catalog import Layer, Sheet
from ..media import check, validate_size

ESCARC2_MAGIC = b"ESC-ARC2"
ACP_MAGIC = b"acp\x00"
LSF_MAGIC = b"LSF\x00"

UI_LSF_PREFIXES = ("ex_", "sys_", "ui_", "btn_", "num_", "cfg_", "title_")


def _next_key(key: int) -> int:
    key ^= 0x65AC9365
    key ^= (((key >> 1) ^ key) >> 3) ^ (((key << 1) ^ key) << 3)
    return key & 0xFFFFFFFF


def is_escarc2(path: Path) -> bool:
    if path.suffix.lower() != ".bin":
        return False
    try:
        with path.open("rb") as f:
            return f.read(8) == ESCARC2_MAGIC
    except OSError:
        return False


def select_escude_containers(bins: list[Path], asset_mode: str) -> tuple[Path, ...]:
    by_stem = {p.stem.lower(): p for p in bins}
    patches = [
        p
        for p in bins
        if p.stem.lower() in {"update", "patch", "append", "img_chs"}
    ]
    if asset_mode == "cg":
        ev = [p for p in bins if p.stem.lower().startswith("ev")]
        if ev:
            return tuple([*ev, *patches])
    else:
        st = [p for p in bins if p.stem.lower().startswith(("st", "stand", "chr", "chara"))]
        if st:
            return tuple([*st, *patches])
    if "gfx" in by_stem:
        return (by_stem["gfx"], *patches)
    return ()


def read_escarc2_index(file) -> list[tuple[str, int, int]]:
    size = file.seek(0, 2)
    if size < 20:
        raise ValueError("不是有效的 ESC-ARC2 封包")
    file.seek(0)
    if file.read(8) != ESCARC2_MAGIC:
        raise ValueError("ESC-ARC2 文件头不匹配")

    key = unpack("<I", file.read(4))[0]
    key = _next_key(key)
    count = unpack("<I", file.read(4))[0] ^ key
    key = _next_key(key)
    names_len = unpack("<I", file.read(4))[0] ^ key

    if not (0 < count <= 250000 and 0 < names_len <= 32 * 1024 * 1024):
        raise ValueError("ESC-ARC2 索引长度无效")
    header_end = 20 + count * 12 + names_len
    if header_end > size:
        raise ValueError("ESC-ARC2 索引越界")

    words = list(unpack(f"<{count * 3}I", file.read(count * 12)))
    for i in range(len(words)):
        key = _next_key(key)
        words[i] ^= key
    names_blob = file.read(names_len)

    entries: list[tuple[str, int, int]] = []
    for i in range(count):
        noff, doff, dsz = words[i * 3 : i * 3 + 3]
        if noff >= names_len or doff + dsz > size:
            raise ValueError("ESC-ARC2 条目偏移越界")
        nul = names_blob.find(b"\x00", noff)
        raw_name = names_blob[noff : nul if nul != -1 else names_len]
        norm_name = raw_name.decode("cp932", "replace").replace("/", "\\").strip("\\")
        if norm_name:
            entries.append((norm_name, doff, dsz))
    return entries


def acp_decompress(data: bytes) -> bytes:
    if len(data) < 8 or data[:4].lower() != ACP_MAGIC:
        return data
    uncomp_len = unpack_from(">I", data, 4)[0]
    if uncomp_len > 64 * 1024 * 1024:
        raise ValueError("ACP 解压目标尺寸异常")

    bit_pos = 64
    total_bits = len(data) * 8
    out = bytearray()
    code_bits = 9
    reset_dict = [bytes([i]) for i in range(256)] + [b"", b"", b""]
    dict_table = list(reset_dict)
    next_code = 259
    prev = b""

    while len(out) < uncomp_len and bit_pos + code_bits <= total_bits:
        byte_idx = bit_pos >> 3
        shift = bit_pos & 7
        need = (shift + code_bits + 7) >> 3
        val = int.from_bytes(data[byte_idx : byte_idx + need], "big")
        code = (val >> (need * 8 - shift - code_bits)) & ((1 << code_bits) - 1)
        bit_pos += code_bits

        if code == 256:
            break
        if code == 257:
            code_bits += 1
            continue
        if code == 258:
            code_bits = 9
            dict_table = list(reset_dict)
            next_code = 259
            prev = b""
            continue

        if code < next_code:
            entry = dict_table[code]
        elif code == next_code and prev:
            entry = prev + prev[:1]
        else:
            raise ValueError("ACP LZW 码流损坏")

        out.extend(entry)
        if prev and next_code < 0x8900:
            dict_table.append(prev + entry[:1])
            next_code += 1
        prev = entry

    return bytes(out[:uncomp_len])


@dataclass(frozen=True)
class LsfRecord:
    stem: str
    x1: int
    y1: int
    x2: int
    y2: int
    slot: int
    state: int
    mode: int
    opacity: int
    order: int


@dataclass(frozen=True)
class LsfTable:
    rel_path: str
    folder: str
    stem: str
    size: tuple[int, int]
    records: tuple[LsfRecord, ...]


def parse_lsf(rel_path: str, raw: bytes) -> LsfTable:
    buf = acp_decompress(raw)
    if len(buf) < 28 or buf[:4] != LSF_MAGIC:
        raise ValueError("不是有效的 LSF 图层表")
    _ver, _m1, _m2, count, cw, ch, _bx, _by = unpack_from("<HHHHiiii", buf, 4)
    validate_size((cw, ch))
    if count < 1 or len(buf) < 28 + count * 164:
        raise ValueError("LSF 图层记录不完整")
    stride = (len(buf) - 28) // count

    records: list[LsfRecord] = []
    for i in range(count):
        rec = buf[28 + i * stride : 28 + (i + 1) * stride]
        stem = rec[:64].split(b"\x00", 1)[0].decode("cp932", "replace").strip()
        if not stem:
            continue
        x1, y1, x2, y2 = unpack_from("<4i", rec, 128)
        if x2 <= x1 or y2 <= y1:
            continue
        slot, state, mode, alpha = rec[152:156]
        records.append(
            LsfRecord(
                stem=stem,
                x1=x1,
                y1=y1,
                x2=x2,
                y2=y2,
                slot=slot,
                state=state,
                mode=mode,
                opacity=alpha if alpha > 0 else 255,
                order=i,
            )
        )

    wp = PureWindowsPath(rel_path)
    folder = wp.parent.as_posix() if str(wp.parent) != "." else ""
    return LsfTable(
        rel_path=rel_path,
        folder=folder,
        stem=wp.stem,
        size=(cw, ch),
        records=tuple(records),
    )


@lru_cache(maxsize=48)
def _read_png_rgba(archive: Path, stamp: int, offset: int, length: int) -> Image.Image:
    if archive.stat().st_mtime_ns != stamp:
        raise ValueError("封包已变更，请重新打开游戏")
    with archive.open("rb") as f:
        f.seek(offset)
        raw = acp_decompress(f.read(length))
    with Image.open(BytesIO(raw)) as im:
        return im.convert("RGBA")


@dataclass(frozen=True)
class EscudeAsset:
    """Single or multi-piece LSF variant composited in local bounding-box coordinates."""

    label_path: Path
    size: tuple[int, int]
    pieces: tuple[tuple[Path, int, int, int, int, int, int], ...]
    # Each piece: (archive, stamp, offset, length, rel_x, rel_y, opacity)

    @property
    def source(self) -> Path:
        return self.label_path

    @property
    def thumb(self) -> Path:
        return self.label_path

    def open_image(self) -> Image.Image:
        if len(self.pieces) == 1:
            arc, stamp, off, sz, rx, ry, op = self.pieces[0]
            im = _read_png_rgba(arc, stamp, off, sz).copy()
            if rx == 0 and ry == 0 and im.size == self.size and op == 255:
                return im
        canvas = Image.new("RGBA", self.size)
        for arc, stamp, off, sz, rx, ry, op in self.pieces:
            tile = _read_png_rgba(arc, stamp, off, sz)
            if op != 255:
                tile = tile.copy()
                tile.putalpha(
                    tile.getchannel("A").point([round(v * op / 255) for v in range(256)])
                )
            canvas.alpha_composite(tile, (rx, ry))
        return canvas

    def open_thumb(self) -> Image.Image:
        im = self.open_image()
        box = im.getbbox()
        if box and box != (0, 0, *im.size):
            im = im.crop(box)
        im.thumbnail((224, 224), Image.Resampling.LANCZOS)
        return im


def _slot_meta(slot: int, has_base_zero: bool, cg_mode: bool) -> tuple[tuple[str, ...], bool]:
    """Return (group_tuple, default_selected) for an LSF layer slot."""
    if cg_mode:
        if slot == 0:
            return (("CG 底图",), True)
        if slot == 255:
            return (("画面叠加",), False)
        if slot >= 10:
            person_idx = slot // 10
            sub = slot % 10
            if sub == 0:
                return ((f"表情 {person_idx}",), True)
            return ((f"面部叠加 {person_idx}",), False)
        if slot == 1:
            return (("表情",), True)
        return ((f"部件 {slot}",), False)

    if slot == 0:
        return (("素体",) if has_base_zero else ("身体 / 服装",), True)
    if slot == 3:
        return (("服装",) if has_base_zero else ("身体 / 服装",), True)
    if slot == 1:
        return (("表情",), True)
    if slot == 2:
        return (("面部叠加",), False)
    if slot == 255:
        return (("附加效果",), False)
    return ((f"部件 {slot}",), False)


def _character_and_pose(stem: str, cg_mode: bool) -> tuple[str, str]:
    if cg_mode:
        m = re.match(r"^(EV_[A-Za-z]+|\d+|[A-Za-z]+)", stem)
        role = m[1].upper() if m else "CG"
        return role, stem

    clean = re.sub(r"^(?:\d+_|st_)", "", stem, flags=re.I)
    if "_" in clean:
        char, pose = clean.split("_", 1)
        return char, pose
    return clean, stem


def library(job, stop, log, progress) -> list[Sheet]:
    cg_mode = getattr(job, "asset_mode", "sprite") == "cg"
    explicit = job.root.is_file()

    # Map normalized relative path (casefolded) -> (archive, stamp, offset, size, orig_rel)
    entry_map: dict[str, tuple[Path, int, int, int, str]] = {}
    lsf_keys: list[str] = []

    for idx, arc in enumerate(job.containers, 1):
        check(stop)
        stamp = arc.stat().st_mtime_ns
        with arc.open("rb") as f:
            for rel, off, sz in read_escarc2_index(f):
                key = rel.casefold()
                if rel.lower().endswith(".lsf") and key not in entry_map:
                    lsf_keys.append(key)
                entry_map[key] = (arc, stamp, off, sz, rel)
        progress(idx, len(job.containers), "正在读取 ESC-ARC2 封包索引")

    parsed_tables: list[LsfTable] = []
    for i, key in enumerate(lsf_keys):
        if i % 32 == 0:
            check(stop)
        arc, stamp, off, sz, rel = entry_map[key]
        stem_low = PureWindowsPath(rel).stem.lower()
        if not explicit and stem_low.startswith(UI_LSF_PREFIXES):
            continue
        try:
            with arc.open("rb") as f:
                f.seek(off)
                tbl = parse_lsf(rel, f.read(sz))
        except (OSError, ValueError):
            continue
        if not tbl.records:
            continue
        if not explicit and not cg_mode and (tbl.size[0] < 200 or tbl.size[1] < 320):
            continue
        parsed_tables.append(tbl)

    # Deduplicate multi-scale zoom directories (e.g. 0\, 1\, 2\ with identical stem & record count):
    # keep the highest-resolution master table per stem!
    best_by_stem: dict[tuple[str, int], LsfTable] = {}
    has_numbered_zoom = any(t.folder.isdigit() for t in parsed_tables)
    if has_numbered_zoom:
        for tbl in parsed_tables:
            sig = (tbl.stem.casefold(), len(tbl.records))
            prev = best_by_stem.get(sig)
            if prev is None or (tbl.size[0] * tbl.size[1]) > (prev.size[0] * prev.size[1]):
                best_by_stem[sig] = tbl
        active_tables = list(best_by_stem.values())
    else:
        active_tables = parsed_tables

    sheets: list[Sheet] = []
    for tbl in sorted(active_tables, key=lambda t: t.stem.casefold()):
        check(stop)
        prefix = f"{tbl.folder}\\" if tbl.folder else ""
        slots_present = {r.slot for r in tbl.records}
        has_base_zero = (0 in slots_present) and (3 in slots_present)

        # Group records by (slot, state, mode) so multi-piece CG states composite cleanly
        variants_by_slot: dict[int, dict[tuple[int, int], list[LsfRecord]]] = defaultdict(
            lambda: defaultdict(list)
        )
        for rec in tbl.records:
            variants_by_slot[rec.slot][(rec.mode, rec.state)].append(rec)

        layers: list[Layer] = []
        for slot, state_dict in variants_by_slot.items():
            grp, default_on = _slot_meta(slot, has_base_zero, cg_mode)
            sorted_states = sorted(state_dict.items(), key=lambda kv: kv[0])
            first_added = False

            for (mode_val, state_val), recs in sorted_states:
                pieces = []
                xs1, ys1, xs2, ys2 = [], [], [], []
                for r in recs:
                    png_key = f"{prefix}{r.stem}.png".replace("/", "\\").casefold()
                    hit = entry_map.get(png_key)
                    if hit is None:
                        alt_key = f"{r.stem}.png".casefold()
                        hit = entry_map.get(alt_key)
                    if hit is None:
                        continue
                    p_arc, p_stamp, p_off, p_sz, _ = hit
                    xs1.append(r.x1)
                    ys1.append(r.y1)
                    xs2.append(r.x2)
                    ys2.append(r.y2)
                    pieces.append((p_arc, p_stamp, p_off, p_sz, r.x1, r.y1, r.opacity))

                if not pieces:
                    continue

                bx1, by1 = min(xs1), min(ys1)
                bx2, by2 = max(xs2), max(ys2)
                rel_pieces = tuple(
                    (pa, ps, po, psz, rx - bx1, ry - by1, rop)
                    for pa, ps, po, psz, rx, ry, rop in pieces
                )
                first_arc = pieces[0][0]
                variant_tag = (
                    f"{recs[0].stem}"
                    if len(recs) == 1 and mode_val == 0
                    else f"{tbl.stem}_s{slot}_{state_val:02d}_m{mode_val}"
                )
                asset = EscudeAsset(
                    label_path=first_arc / f"{tbl.folder}_{variant_tag}",
                    size=(bx2 - bx1, by2 - by1),
                    pieces=rel_pieces,
                )

                if len(recs) == 1 and mode_val == 0:
                    card_title = recs[0].stem
                elif mode_val:
                    card_title = f"状态 {state_val:02d} (差分 {mode_val})"
                else:
                    card_title = f"状态 {state_val:02d}"

                vis = bool(default_on and not first_added)
                first_added = True
                layers.append(
                    Layer(
                        asset=asset,
                        name=card_title,
                        group=grp,
                        x=bx1,
                        y=by1,
                        opacity=255,
                        rank=min(r.order for r in recs),
                        match="精确",
                        visible=vis,
                    )
                )

        if layers:
            layers.sort(key=lambda l: l.rank)
            char, pose = _character_and_pose(tbl.stem, cg_mode)
            sheets.append(Sheet(char, pose, tbl.size, layers, job.containers[0] / tbl.rel_path))

    if not sheets:
        label_kind = "事件 CG" if cg_mode else "人物立绘"
        raise ValueError(f"未在 ESC-ARC2 封包中找到可读取的{label_kind}")

    log("success", f"已加载 {len(sheets)} 个 Escude 画布。")
    return sheets

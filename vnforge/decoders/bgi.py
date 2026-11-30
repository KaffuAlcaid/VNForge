"""Index BGI / Ethornell archives in Python; decode raw rasters natively and CompressedBG via local reader."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
import hashlib
from io import BytesIO
from pathlib import Path
import re
from struct import unpack_from
from tempfile import TemporaryDirectory
from threading import Event

from PIL import Image

from ..catalog import Layer, Sheet
from ..media import cache_dir, check, process, validate_size
from ..toolkit import prepare

FORMATS = {b"PackFile    ": (16, 32), b"BURIKO ARC20": (96, 128)}
CBG = b"CompressedBG___\0"

SKIP_ARCHIVE_RE = re.compile(
    r"^(?:sys(?:grp|prg|tem)?|data0[1345]\d*|sound\d*|voice\d*|bgm\d*|se\d*|scr\d*|scn\d*|mov\d*)$",
    re.I,
)
UI_ENTRY_PREFIXES = (
    "select",
    "thum",
    "tum",
    "map",
    "mask",
    "msk",
    "btn",
    "sys",
    "sg",
    "att",
    "black",
    "white",
    "staff",
    "ed_",
    "memory_",
    "logo",
    "title",
    "save",
    "load",
    "conf",
    "cnfg",
    "wnd",
    "win",
    "cur",
    "font",
    "num",
    "icon",
)

TAT_RE = re.compile(r"^tat_(?:zz|z)?(\d{2})", re.I)
SCALED_RE = re.compile(r"^(?:LL|L|M|S)_([a-z]{2,8})_\d+", re.I)
ALPHA_PREFIX_RE = re.compile(r"^([a-z]{1,6}?)_?\d", re.I)
DIGIT_PREFIX_RE = re.compile(r"^(\d{2})\d{2}[a-z]", re.I)
CG_SCENE_RE = re.compile(r"^([a-z]{1,6}_?\d{2,5})(?:[a-z]\d*|_.*)?$", re.I)


def is_NonArtArchive(path: Path) -> bool:
    return bool(SKIP_ARCHIVE_RE.match(path.stem))


def directory(file, sample: bool = False):
    size = file.seek(0, 2)
    file.seek(0)
    head = file.read(16)
    if len(head) != 16 or head[:12] not in FORMATS:
        raise ValueError("不是 BGI 封包")
    name_len, stride = FORMATS[head[:12]]
    count = unpack_from("<I", head, 12)[0]
    start = 16 + count * stride
    if not 0 < count <= 200000 or start > size:
        raise ValueError("BGI 文件表无效")
    if sample:
        step_count = min(count, 24)
        ids = sorted({i * (count - 1) // max(1, step_count - 1) for i in range(step_count)})
    else:
        ids = range(count)
    for i in ids:
        file.seek(16 + i * stride)
        rec = file.read(stride)
        if len(rec) != stride:
            raise ValueError("BGI 索引被截断")
        name = (
            rec[:name_len]
            .split(b"\0", 1)[0]
            .decode("cp932", "replace")
            .replace("\\", "/")
            .split("/")[-1]
        )
        off, n = unpack_from("<II", rec, name_len)
        off += start
        if not name or off + n > size:
            raise ValueError("BGI 条目越界")
        yield name, off, n


def inspect_entry_header(header: bytes) -> tuple[str, int, int, int] | None:
    """Return (kind, width, height, bpp) for CBG or raw BMP/PNG/JPEG headers."""
    if len(header) >= 24 and header[:16] == CBG:
        w, h, bpp = unpack_from("<HHI", header, 16)
        if w > 0 and h > 0 and bpp in (8, 24, 32):
            return ("cbg", w, h, bpp)
        return None
    if len(header) >= 30 and header[:2] == b"BM":
        dib_size = unpack_from("<I", header, 14)[0]
        if dib_size >= 40:
            w, h = unpack_from("<ii", header, 18)
            bpp = unpack_from("<H", header, 28)[0]
            h = abs(h)
            if w > 0 and h > 0 and bpp in (8, 24, 32):
                return ("raw", w, h, bpp)
    if len(header) >= 26 and header.startswith(b"\x89PNG\r\n\x1a\n"):
        w, h = unpack_from(">II", header, 16)
        color_type = header[25]
        bpp = 32 if color_type in (4, 6) else 24
        if w > 0 and h > 0:
            return ("raw", w, h, bpp)
    return None


def _is_ui_name(low: str) -> bool:
    return low.startswith(UI_ENTRY_PREFIXES)


def sprite_role(name: str, w: int, h: int, bpp: int) -> str | None:
    if bpp != 32:
        return None
    low = Path(name).stem.lower()
    if _is_ui_name(low) or low.startswith(("bg", "ev", "cg", "hcg", "ef", "spc")):
        return None
    if w < 150 or h < 260 or (w / h) > 2.2:
        return None
    if (w, h) in {(640, 480), (800, 600), (1024, 768), (1280, 720), (1920, 1080), (2560, 1440)}:
        return None
    if m := TAT_RE.match(low):
        return f"TAT_{m[1]}"
    if m := SCALED_RE.match(low):
        return m[1].upper()
    if m := ALPHA_PREFIX_RE.match(low):
        return m[1].upper()
    if m := DIGIT_PREFIX_RE.match(low):
        return f"角色 {m[1]}"
    return "立绘"


def cg_role_and_scene(name: str, w: int, h: int, bpp: int) -> tuple[str, str] | None:
    low = Path(name).stem.lower()
    if _is_ui_name(low) or low.startswith(("bg", "ef", "tat_", "ll_", "l_", "m_", "s_")):
        return None
    if w < 640 or h < 480 or w < h:
        return None
    is_ev_named = low.startswith(("ev", "cg", "hcg", "spc", "ci", "ic"))
    if bpp == 32 and not is_ev_named:
        return None
    if bpp == 8:
        return None

    m_char = re.match(r"^(?:ev|cg|hcg)[_-]?([a-z]{1,6}|\d{2})", low)
    if m_char:
        role = m_char[1].upper()
    elif m_pre := ALPHA_PREFIX_RE.match(low):
        role = m_pre[1].upper()
    else:
        role = "CG"

    m_scene = CG_SCENE_RE.match(low)
    scene = m_scene[1] if m_scene else low
    return role, scene


def has_images(path: Path, *, portraits: bool = True, explicit: bool = False) -> bool:
    if not explicit and is_NonArtArchive(path):
        return False
    try:
        with path.open("rb") as f:
            for name, off, n in directory(f, sample=True):
                if n < 32:
                    continue
                f.seek(off)
                info = inspect_entry_header(f.read(48))
                if not info:
                    continue
                _, w, h, bpp = info
                if explicit:
                    return True
                if portraits and sprite_role(name, w, h, bpp):
                    return True
                if not portraits and cg_role_and_scene(name, w, h, bpp):
                    return True
    except (ValueError, OSError):
        pass
    return False


@dataclass(frozen=True)
class BgiAsset:
    archive: Path
    stamp: int
    name: str
    offset: int
    length: int
    size: tuple[int, int]
    kind: str  # "cbg" or "raw"
    reader: Path | None
    timeout: int
    cache_folder: Path | None = None

    @property
    def source(self) -> Path:
        return self.archive / self.name

    @property
    def thumb(self) -> Path:
        return self.source

    def open_image(self) -> Image.Image:
        raw_bytes = decoded_bytes(self)
        with Image.open(BytesIO(raw_bytes)) as im:
            if im.size != self.size:
                raise ValueError("BGI 解码尺寸与文件头不符")
            return im.convert("RGBA")

    def open_thumb(self) -> Image.Image:
        im = self.open_image()
        box = im.getbbox()
        if box and box != (0, 0, *im.size):
            im = im.crop(box)
        im.thumbnail((224, 224), Image.Resampling.LANCZOS)
        return im


@lru_cache(maxsize=24)
def decoded_bytes(asset: BgiAsset) -> bytes:
    if asset.archive.stat().st_mtime_ns != asset.stamp:
        raise ValueError("资源已更新，请重新打开游戏")

    if asset.kind == "raw":
        with asset.archive.open("rb") as f:
            f.seek(asset.offset)
            data = f.read(asset.length)
        if len(data) != asset.length:
            raise ValueError("BGI 原始图片不完整")
        return data

    cache_file: Path | None = None
    if asset.cache_folder is not None:
        digest = hashlib.blake2b(
            f"{asset.archive.name}:{asset.stamp}:{asset.offset}:{asset.length}".encode(),
            digest_size=12,
        ).hexdigest()
        cache_file = asset.cache_folder / f"{digest}.png"
        if cache_file.is_file():
            return cache_file.read_bytes()

    if asset.reader is None or not asset.reader.is_file():
        raise ValueError("解码 BGI CompressedBG 需要 arc_unpacker.exe，请使用完整版或在设置中指定路径。")

    with (
        TemporaryDirectory(prefix="vnforge-cbg-") as tmp,
        asset.archive.open("rb") as f,
    ):
        work = Path(tmp)
        src = work / "layer.cbg"
        out = work / "out"
        out.mkdir()
        f.seek(asset.offset)
        data = f.read(asset.length)
        if len(data) != asset.length:
            raise ValueError("BGI 图层不完整")
        src.write_bytes(data)
        process(
            [asset.reader, "--no-color", "--dec=bgi/cbg", "--out=" + str(out), src],
            asset.reader.parent,
            Event(),
            asset.timeout,
        )
        png_bytes = (out / "layer.png").read_bytes()
        if cache_file is not None:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            tmp_out = cache_file.with_suffix(".tmp")
            tmp_out.write_bytes(png_bytes)
            tmp_out.replace(cache_file)
        return png_bytes


def library(job, stop, log, progress):
    cg_mode = getattr(job, "asset_mode", "sprite") == "cg"
    explicit = job.root.is_file()
    cbg_cache = (job.cache / "bgi") if getattr(job, "cache", None) else None

    raw_items: list[tuple[str, str, Path, int, str, int, int, tuple[int, int], str]] = []
    needs_cbg_reader = False

    for k, p in enumerate(job.containers, 1):
        check(stop)
        if not explicit and is_NonArtArchive(p):
            continue
        stamp = p.stat().st_mtime_ns
        with p.open("rb") as f:
            for i, (name, off, n) in enumerate(directory(f)):
                if i % 256 == 0:
                    check(stop)
                if not 32 <= n <= 192 * 1024**2:
                    continue
                f.seek(off)
                info = inspect_entry_header(f.read(48))
                if not info:
                    continue
                kind, w, h, bpp = info
                validate_size((w, h))

                if cg_mode:
                    res = cg_role_and_scene(name, w, h, bpp)
                    if not res:
                        if explicit:
                            res = (p.stem, Path(name).stem)
                        else:
                            continue
                    char, scene = res
                else:
                    char = sprite_role(name, w, h, bpp)
                    if not char:
                        if explicit:
                            char = p.stem
                        else:
                            continue
                    scene = name

                if kind == "cbg":
                    needs_cbg_reader = True
                raw_items.append((char, scene, p, stamp, name, off, n, (w, h), kind))
        progress(k, len(job.containers), "正在读取 BGI 索引")

    if not raw_items:
        label_kind = "事件 CG" if cg_mode else "立绘图层"
        raise ValueError(f"未在 BGI 封包中找到可读取的{label_kind}")

    exe: Path | None = None
    if needs_cbg_reader:
        exe = prepare(
            "static_cli",
            stop,
            progress,
            custom_path=job.tool or None,
            extra_dir=getattr(job, "tools_dir", "") or None,
        )

    sheets: list[Sheet] = []
    if cg_mode:
        grouped: dict[tuple[str, str, tuple[int, int]], list[BgiAsset]] = defaultdict(list)
        for char, scene, p, stamp, name, off, n, sz, kind in raw_items:
            asset = BgiAsset(p, stamp, name, off, n, sz, kind, exe, job.timeout, cbg_cache)
            grouped[(char, scene, sz)].append(asset)
        for (char, scene, sz), assets in sorted(grouped.items(), key=lambda x: (x[0][0], x[0][1])):
            assets.sort(key=lambda a: a.name.casefold())
            layers = [
                Layer(
                    a,
                    a.name,
                    ("CG 差分",),
                    0,
                    0,
                    255,
                    idx,
                    "原图",
                    visible=(idx == 0),
                )
                for idx, a in enumerate(assets)
            ]
            sheets.append(Sheet(char, scene, sz, layers, assets[0].source))
    else:
        for char, _scene, p, stamp, name, off, n, sz, kind in raw_items:
            asset = BgiAsset(p, stamp, name, off, n, sz, kind, exe, job.timeout, cbg_cache)
            sheets.append(
                Sheet(
                    char,
                    name,
                    sz,
                    [Layer(asset, name, ("原图",), 0, 0, 255, 0, "原图")],
                    asset.source,
                )
            )

    log("success", f"已找到 {len(sheets)} 个 BGI 画布，选中后按需解码并缓存。")
    return sheets

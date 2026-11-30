"""Index BGI archives in Python. Decode a selected CompressedBG entry with the local reader."""

from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import re
from struct import unpack_from
from tempfile import TemporaryDirectory
from threading import Event

from PIL import Image

from ..catalog import Layer, Sheet
from ..media import check, process, validate_size
from ..toolkit import prepare

FORMATS = {b"PackFile    ": (16, 32), b"BURIKO ARC20": (96, 128)}
CBG = b"CompressedBG___\0"
TAT = re.compile(r"tat_(?:zz|z)?(\d{2})", re.I)
LL = re.compile(r"(?:LL|L|M|S)_([a-z]{2,8})_\d+_", re.I)
ID = re.compile(r"([a-z]{1,4})?\d{4}[a-z]{2}\d?(?:_l)?$", re.I)


def directory(file, sample=False):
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
        ids = sorted({i * (count - 1) // 7 for i in range(8)})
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


def role(name):
    for pattern in (TAT, LL, ID):
        m = pattern.fullmatch(name) if pattern is ID else pattern.match(name)
        if m:
            # Background names such as bg1013ee also fit the short pattern.
            if pattern is ID and name.lower().startswith(("bg", "ev", "ef", "sys")):
                return None
            return (m[1] or "立绘").upper()
    return None


def has_images(path, *, portraits=True):
    try:
        with path.open("rb") as f:
            for name, off, n in directory(f, True):
                if (not portraits or role(name)) and n >= 22:
                    f.seek(off)
                    if f.read(16) == CBG:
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
    size: tuple
    reader: Path
    timeout: int

    @property
    def source(self):
        return self.archive / self.name

    @property
    def thumb(self):
        return self.source

    def open_image(self):
        with Image.open(BytesIO(decoded_png(self))) as im:
            if im.size != self.size:
                raise ValueError("BGI 解码尺寸与文件头不符")
            return im.convert("RGBA")

    def open_thumb(self):
        im = self.open_image()
        box = im.getbbox()
        if box:
            im = im.crop(box)
        im.thumbnail((224, 224), Image.Resampling.LANCZOS)
        return im


@lru_cache(maxsize=12)
def decoded_png(asset):
    if asset.archive.stat().st_mtime_ns != asset.stamp:
        raise ValueError("资源已更新，请重新打开游戏")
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
        return (out / "layer.png").read_bytes()


def cg_role(name: str):
    low = name.lower()
    if low.startswith(("bg", "ef", "sys", "msk", "mask", "btn", "ui")):
        return None
    m = re.match(r"^(?:ev|cg|hcg)[_-]?([a-z]{1,6}|\d{2})", low)
    if m:
        return m[1].upper()
    return None


def library(job, stop, log, progress):
    exe = prepare(
        "static_cli",
        stop,
        progress,
        custom_path=job.tool or None,
        extra_dir=getattr(job, "tools_dir", "") or None,
    )
    cg_mode = getattr(job, "asset_mode", "sprite") == "cg"
    sheets = []
    explicit = job.root.is_file()
    for k, p in enumerate(job.containers, 1):
        check(stop)
        stamp = p.stat().st_mtime_ns
        with p.open("rb") as f:
            for i, (name, off, n) in enumerate(directory(f)):
                if i % 128 == 0:
                    check(stop)
                if not 24 <= n <= 192 * 1024**2:
                    continue
                char = cg_role(name) if cg_mode else role(name)
                if not char and not explicit and not cg_mode:
                    continue
                f.seek(off)
                h = f.read(24)
                if h[:16] != CBG:
                    continue
                w, height = unpack_from("<HH", h, 16)
                validate_size((w, height))
                if cg_mode and not char:
                    if explicit or (
                        w >= 640
                        and height >= 480
                        and w >= height
                        and not name.lower().startswith(("bg", "sys", "ef", "tat", "ll_", "l_", "m_", "s_"))
                    ):
                        char = "CG"
                    else:
                        continue
                a = BgiAsset(p, stamp, name, off, n, (w, height), exe, job.timeout)
                sheets.append(
                    Sheet(
                        char or p.stem,
                        name,
                        a.size,
                        [Layer(a, name, ("原图",), 0, 0, 255, 0, "原图")],
                        a.source,
                    )
                )
        progress(k, len(job.containers), "正在读取 BGI 索引")
    if not sheets:
        raise ValueError("这个封包没有可读取的 BGI 立绘图层")
    log("success", f"已找到 {len(sheets)} 个 BGI 图片条目，选中后按需读取。")
    return sheets

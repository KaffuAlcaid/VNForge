"""Static archive reader: pure-Python XP3 direct extraction with arc_unpacker fallback."""

from __future__ import annotations

from pathlib import Path

from ..decoders.xp3 import XP3_MAGIC, extract_plain_xp3, read_xp3_index
from ..media import check, process, sniff
from ..toolkit import prepare

RASTER_KINDS = {"PNG", "JPEG", "BMP", "WEBP", "TLG0", "TLG5", "TLG6"}


def _has_usable_images(folder: Path, stop) -> bool:
    if not folder.is_dir() or folder.is_symlink():
        return False
    for f in folder.rglob("*"):
        check(stop)
        if f.is_file() and not f.is_symlink():
            try:
                with f.open("rb") as h:
                    if sniff(h.read(64)) in RASTER_KINDS:
                        return True
            except OSError:
                continue
    return False


def extract(job, stop, log, progress):
    if _has_usable_images(job.root, stop):
        log("info", f"复用已提取缓存目录：{job.root.name}")
        return None

    with job.archive.open("rb") as src:
        header = src.read(12)

    is_dracuriot = bool(
        job.game and (job.archive.parent / "dracuriot.exe").is_file()
    )
    if header.startswith(XP3_MAGIC) and not is_dracuriot:
        state, _ = read_xp3_index(job.archive)
        if state == "plain":
            job.root.mkdir(parents=True, exist_ok=True)
            written = extract_plain_xp3(job.archive, job.root, stop, progress)
            log("success", f"纯 Python 直解 {job.archive.name} 完成，共写出 {len(written)} 个条目")
            return written

    exe = (
        Path(job.tool)
        if job.tool and Path(job.tool).is_file()
        else prepare(
            "static_cli",
            stop,
            progress,
            custom_path=job.tool or None,
            extra_dir=getattr(job, "tools_dir", "") or None,
        )
    )
    job.root.mkdir(parents=True, exist_ok=True)
    progress(0, 0, f"正在解包 {job.archive.name}")
    decoder = []
    if header.startswith(b"XP3\r\n "):
        preset = "dracuriot" if is_dracuriot else "noop"
        decoder = ["--dec=kirikiri/xp3", "--plugin=" + preset]
    elif header in (b"PackFile    ", b"BURIKO ARC20"):
        decoder = ["--dec=bgi/arc"]

    try:
        process(
            [
                exe,
                "--no-color",
                *decoder,
                "--out=" + str(job.root),
                str(job.archive.resolve()),
            ],
            exe.parent,
            stop,
            job.timeout,
        )
    except RuntimeError as exc:
        log("warn", str(exc))
        if _has_usable_images(job.root, stop):
            log("warn", "部分条目未能解出，继续导入已成功写出的图像。")
            return None
        raise ValueError(
            "静态解包器未能读取该封包。若是加密游戏，请拖入包含游戏主程序的完整安装目录进行一键动态提取。"
        ) from exc
    return None

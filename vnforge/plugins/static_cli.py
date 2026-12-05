"""Static archive reader: pure-Python XP3 direct extraction with arc_unpacker fallback."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import tempfile

from ..decoders.xp3 import XP3_MAGIC, extract_plain_xp3, read_xp3_index
from ..media import check, process, sniff
from ..toolkit import prepare

RASTER_KINDS = {"PNG", "JPEG", "BMP", "WEBP", "TLG0", "TLG5", "TLG6"}
DONE = ".vnforge_done.json"
SIGNATURES = {
    ".cpz": ((b"CPZ5", "purple-software/cpz5"), (b"CPZ6", "purple-software/cpz6")),
    ".lpk": ((b"LPK1", "lucifen/lpk"),),
    ".abmp": ((b"ABMP7", "qlie/abmp7"), (b"abmp10\0", "qlie/abmp10")),
    ".int": ((b"KIF\0", "cat-system/int"),),
    ".hg3": ((b"HG-3", "cat-system/hg3"),),
    ".ypf": ((b"YPF\0", "yuris/ypf"),),
    ".afa": ((b"AFAH", "alice-soft/afa"),),
    ".qnt": ((b"QNT\0", "alice-soft/qnt"),),
    ".rct": ((b"\x98\x5a\x92\x9aT", "majiro/rct"),),
    ".rc8": ((b"\x98\x5a\x92\x9a8", "majiro/rc8"),),
}


def static_decoder(path: Path, header: bytes) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pack":
        try:
            with path.open("rb") as src:
                src.seek(-28, 2)
                if re.fullmatch(rb"FilePackVer\d\.\d\0\0", src.read(16)):
                    return "qlie/pack"
        except OSError:
            pass
    return next((name for magic, name in SIGNATURES.get(suffix, ()) if header.startswith(magic)), "")


def _fingerprint(archive: Path) -> dict:
    st = archive.stat()
    return {"version": 1, "archive": archive.name, "size": st.st_size, "mtime_ns": st.st_mtime_ns}


def static_cache_ready(folder: Path, archive: Path, stop) -> bool:
    try:
        with (folder / DONE).open("rb") as marker:
            if json.loads(marker.read(4096)) != _fingerprint(archive):
                return False
    except (OSError, ValueError):
        return False
    return _has_usable_images(folder, stop)


def _mark_done(job, fingerprint, stop):
    check(stop)
    if fingerprint != _fingerprint(job.archive):
        raise ValueError("解包期间源封包已更改，请重新打开")
    f = tempfile.NamedTemporaryFile(dir=job.root, mode="w", encoding="utf-8", delete=False)
    tmp = Path(f.name)
    try:
        with f:
            json.dump(fingerprint, f, ensure_ascii=False)
        tmp.replace(job.root / DONE)
    finally:
        tmp.unlink(missing_ok=True)


def _qlie_game_args(exe: Path, job) -> list[str]:
    folder = job.archive.parent
    game = job.game
    if not game or game.parent != folder or not game.is_file():
        candidates = [p for p in folder.glob("*.exe") if p.is_file() and not re.search(
            r"unins|setup|config|patch|crash|report|bootstrap", p.stem, re.I
        )]
        if len(candidates) != 1:
            return []
        game = candidates[0]
    try:
        help_text = subprocess.run(
            [exe, "--help", "--dec=qlie/pack"], cwd=exe.parent,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=min(5, job.timeout), check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return ["--game-exe=" + str(game.resolve())] if re.search(rb"(?m)^\s*--game-exe[=\s]", help_text) else []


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
    if static_cache_ready(job.root, job.archive, stop):
        log("info", f"复用已提取缓存目录：{job.root.name}")
        return None

    fingerprint = _fingerprint(job.archive)
    (job.root / DONE).unlink(missing_ok=True)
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
            _mark_done(job, fingerprint, stop)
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
    elif name := static_decoder(job.archive, header):
        decoder = ["--dec=" + name]
        if name == "qlie/pack":
            decoder.extend(_qlie_game_args(exe, job))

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
    except (RuntimeError, TimeoutError) as exc:
        log("warn", str(exc))
        if _has_usable_images(job.root, stop):
            log("warn", "部分条目未能解出，继续导入已成功写出的图像。")
            return None
        raise ValueError(
            f"静态解包器未能读取 {job.archive.name}：{exc}"
        ) from exc
    _mark_done(job, fingerprint, stop)
    return None

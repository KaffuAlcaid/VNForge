"""Automated KiriKiri dynamic extraction launcher and live output directory takeover."""

from __future__ import annotations

from hashlib import blake2b
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import time

from ..intake import files
from ..media import check

HANDOFF_READY = "已监听到实时写出文件，提取完成后将自动归档至 ./data 并进入工坊"
YUA_OPENED = "已打开 YuaExtract："
HASH_LOG_NAMES = {
    "filenamehash.log",
    "directoryhash.log",
    "universal.log",
    "hashrestore_recoverednames.lst",
    "hashrestore_recoverednames.txt",
}


def pe32(path: Path) -> bool:
    with path.open("rb") as h:
        if h.read(2) != b"MZ":
            return False
        h.seek(60)
        offset = h.read(4)
        if len(offset) != 4:
            return False
        h.seek(struct.unpack("<I", offset)[0])
        return h.read(6) == b"PE\0\0\x4c\x01"


def snapshot(root: Path, stop) -> dict[Path, tuple[int, int]]:
    result: dict[Path, tuple[int, int]] = {}
    if root.is_symlink() or root.resolve() != root.absolute():
        raise ValueError(f"输出目录指向了其他位置：{root}")
    if not root.exists():
        return result
    for f in files(root, stop):
        try:
            s = f.stat()
            result[f.resolve()] = (s.st_mtime_ns, s.st_size)
        except OSError:
            pass
    return result


def _changed_files(root: Path, before, stop) -> set[Path]:
    return {p for p, stamp in snapshot(root, stop).items() if before.get(p) != stamp}


def _file_fingerprint(p: Path) -> tuple[int, bytes]:
    with p.open("rb") as f:
        size = os.fstat(f.fileno()).st_size
        head = f.read(4096)
        f.seek(max(0, size - 4096))
        return size, blake2b(head + f.read(4096)).digest()


def _same_contents(a: Path, b: Path) -> bool:
    # Large files can have identical headers and trailers but different payloads.
    with a.open("rb") as left, b.open("rb") as right:
        while True:
            block = left.read(256 * 1024)
            if block != right.read(256 * 1024):
                return False
            if not block:
                return True


def _collect_hash_maps(tool_dir: Path, game_dir: Path, maps_dest: Path | None) -> list[Path]:
    found: list[Path] = []
    search_dirs = [
        tool_dir / "Log",
        tool_dir / "StringHash",
        tool_dir / "StringHashDumper_Output",
        tool_dir / "StaticHash_Output",
        game_dir / "Log",
        game_dir / "Extractor_Log",
        game_dir / "StringHash",
        game_dir / "StringHashDumper_Output",
        game_dir / "Restored_Extractor_Output",
        game_dir / "StaticHash_Output",
    ]
    seen: set[Path] = set()
    for d in search_dirs:
        if not d.is_dir():
            continue
        try:
            for f in d.rglob("*"):
                if f.is_file() and f.name.lower() in HASH_LOG_NAMES:
                    rp = f.resolve()
                    if rp not in seen:
                        seen.add(rp)
                        found.append(rp)
        except OSError:
            continue

    if maps_dest and found:
        maps_dest.mkdir(parents=True, exist_ok=True)
        persisted: list[Path] = []
        for idx, src in enumerate(found, 1):
            dst = maps_dest / f"{idx:02d}_{src.name}"
            try:
                shutil.copy2(src, dst)
                persisted.append(dst.resolve())
            except OSError:
                persisted.append(src)
        return persisted
    return found


def _archive_outputs(
    before: dict[Path, dict[Path, tuple[int, int]]],
    extractor_base: Path,
    dest_root: Path,
    archive_stem: str,
    stop,
    progress,
    log,
) -> tuple[Path, set[Path]]:
    named: dict[tuple[int, bytes], list[Path]] = {}
    items: list[tuple[Path, Path]] = []
    duplicates: dict[Path, Path] = {}
    for base, initial in before.items():  # Restored, static, then raw.
        for src in sorted(_changed_files(base, initial, stop)):
            check(stop)
            fp = _file_fingerprint(src)
            if base == extractor_base:
                match = next((p for p in named.get(fp, ()) if _same_contents(src, p)), None)
                if match is not None:
                    if src not in initial:
                        duplicates[src] = match
                    continue
            else:
                named.setdefault(fp, []).append(src)
            items.append((src, src.relative_to(base)))

    subdirs = {rel.parts[0] for _, rel in items if len(rel.parts) > 1}
    sub_name = next(iter(subdirs)) if len(subdirs) == 1 else None
    if sub_name and sub_name.casefold() != archive_stem.casefold():
        parent = dest_root.parent
        dest_root = (parent / sub_name).resolve()
        if dest_root.parent != parent:
            raise ValueError(f"归档目录指向了其他位置：{dest_root}")

    migrated: set[Path] = set()
    archived: dict[Path, Path] = {}
    total = len(items)
    for idx, (src, rel) in enumerate(items, 1):
        check(stop)
        if sub_name and len(rel.parts) > 1:
            rel = rel.relative_to(sub_name)
        dst = (dest_root / rel).resolve()
        if not dst.is_relative_to(dest_root):
            raise ValueError(f"归档文件超出目标目录：{rel}")
        if dst in migrated:
            if _same_contents(src, dst):
                archived[src] = dst
            else:
                log("warn", f"同名文件内容不同，已在原目录保留：{src}")
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(src, dst)
        except OSError:
            shutil.copy2(src, dst)
            try:
                src.unlink()
            except OSError:
                pass
        migrated.add(dst)
        archived[src] = dst
        if idx == 1 or idx == total or idx % 32 == 0:
            progress(idx, total, "正在归档解包数据至 ./data 目录")

    for src, match in duplicates.items():
        check(stop)
        if match in archived and _same_contents(src, archived[match]):
            src.unlink()
    for base in before:
        if base.is_dir():
            for folder_name, _, _ in os.walk(base, topdown=False):
                folder = Path(folder_name)
                if folder == base or folder.resolve() != folder:
                    continue
                try:
                    folder.rmdir()
                except OSError:
                    pass
    return dest_root, migrated


def extract(job, stop, log, progress):
    if os.name != "nt":
        raise ValueError("KiriKiri 动态提取仅支持 Windows 环境")
    tool = Path(job.tool).resolve() if job.tool else None
    game, archive = job.game, job.archive
    if not tool or not tool.is_file():
        raise ValueError("动态提取组件未就绪，请检查 tools/ 目录或在右上角设置中配置路径")
    if not game or not game.is_file() or not pe32(game):
        raise ValueError("未能识别 32 位游戏主程序，请拖入包含游戏 EXE 的完整安装目录")
    if not archive or not archive.is_file():
        raise ValueError("未找到目标立绘封包")
    with archive.open("rb") as f:
        if f.read(11) != b"XP3\r\n \n\x1a\x8bg\x01":
            raise ValueError("目标文件不是有效的 XP3 封包")

    game_dir = game.resolve().parent
    restored_base = game_dir / "Restored_Extractor_Output"
    static_base = game_dir / "StaticHash_Output"
    extractor_base = game_dir / "Extractor_Output"
    before = {base: snapshot(base, stop) for base in (restored_base, static_base, extractor_base)}
    dest_root = job.root.resolve()

    log_dirs = [
        tool.parent / "Log",
        game.parent / "Log",
        game.parent / "Extractor_Log",
    ]
    offsets: dict[Path, tuple[int, int]] = {}
    for d in log_dirs:
        if d.is_dir():
            for f in d.glob("*.log"):
                try:
                    st = f.stat()
                    offsets[f] = (st.st_ino, st.st_size)
                except OSError:
                    pass

    proc = subprocess.Popen(
        [str(tool), str(game.resolve())],
        cwd=tool.parent,
        stdin=subprocess.DEVNULL,
        env={**os.environ, "YUA_LEGACY_WIN32": "1"},
    )
    opened = f"{YUA_OPENED}{game.name} → {archive.name}"
    log("info", opened)
    progress(0, 0, opened)

    tails: dict[Path, str] = {}
    last_count = 0
    next_scan = time.monotonic() + 0.8

    done_pattern = re.compile(
        r"Extract (?:Completed|Successed|Completed With Errors):\s*(.+?)\s*$",
        re.I,
    )

    while True:
        check(stop)
        now_ts = time.monotonic()

        for d in log_dirs:
            if not d.is_dir():
                continue
            for f in d.glob("*.log"):
                try:
                    st = f.stat()
                    size = st.st_size
                    inode, offset = offsets.get(f, (st.st_ino, 0))
                    if inode != st.st_ino or size < offset:
                        offset = 0
                        tails.pop(f, None)
                    if size == offset:
                        continue
                    with f.open("rb") as h:
                        head = h.read(120)
                        h.seek(offset if size >= offset else 0)
                        raw = h.read(2 * 1024 * 1024)
                        offsets[f] = (st.st_ino, h.tell())
                    enc = (
                        "utf-16-le"
                        if head.startswith(b"\xff\xfe") or head[1:40:2].count(0) > 4
                        else "utf-8"
                    )
                    part = tails.get(f, "") + raw.decode(enc, "ignore")
                    lines = part.splitlines(keepends=True)
                    tails[f] = (
                        lines.pop()[-512:]
                        if lines and not lines[-1].endswith(("\n", "\r"))
                        else ""
                    )
                    for line in lines:
                        m = done_pattern.search(line)
                        if m:
                            finished_pkg = Path(m[1].strip().strip('"')).name
                            if "with errors" in line.casefold():
                                log("warn", f"提取器报告部分条目异常（{finished_pkg}），将接管已成功写出的资源")
                            else:
                                log("success", f"检测到提取完成信号：{finished_pkg}")
                            progress(0, 0, f"{HANDOFF_READY}（已完成 {finished_pkg}，可继续拖入其他封包或执行步骤 2、3；全部完成后关闭 YuaExtract 或点击「立即接管」）")
                        elif "CxdecPeUnpacker.dll" in line and "code=126" in line:
                            log(
                                "error",
                                "外部提取器缺少脱壳依赖模块 (CxdecPeUnpacker.dll)，请更新 tools/ 下的完整版提取器"
                            )
                except OSError:
                    continue

        if now_ts >= next_scan:
            changed_count = sum(len(_changed_files(base, initial, stop)) for base, initial in before.items())
            if changed_count > 0 and changed_count != last_count:
                progress(0, 0, f"{HANDOFF_READY}（已捕获 {changed_count} 个文件）")
            last_count = changed_count
            next_scan = now_ts + 1.2

        rc = proc.poll()
        manual_done = job.finished.is_set()
        exited_done = rc is not None

        if manual_done or exited_done:
            if job.stringhash:
                maps_dir = (
                    (job.project_dir / "maps")
                    if getattr(job, "project_dir", None)
                    else (dest_root.parent.parent / "maps")
                )
                job.maps.extend(_collect_hash_maps(tool.parent, game_dir, maps_dir))

            dest_root, migrated = _archive_outputs(
                before, extractor_base, dest_root, archive.stem, stop, progress, log
            )
            if not migrated:
                if rc not in (None, 0):
                    raise RuntimeError(f"动态提取器异常退出（退出码 {rc}），未检测到新提取文件")
                raise ValueError(
                    "动态提取结束，但未在输出目录检测到新提取的立绘文件。"
                )

            job.root = dest_root

            log("success", f"已归档 {len(migrated)} 个解包文件至 {dest_root}")
            return migrated

        stop.wait(0.4)

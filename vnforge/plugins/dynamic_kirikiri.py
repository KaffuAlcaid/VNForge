"""Automated KiriKiri dynamic extraction launcher and live output directory takeover."""

from __future__ import annotations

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
HASH_LOG_NAMES = {
    "filenamehash.log",
    "directoryhash.log",
    "universal.log",
    "hashrestore_recoverednames.lst",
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
    if not root.exists():
        return result
    for f in files(root, stop):
        try:
            s = f.stat()
            if s.st_size > 0:
                result[f.resolve()] = (s.st_mtime_ns, s.st_size)
        except OSError:
            pass
    return result


def _collect_hash_maps(tool_dir: Path, game_dir: Path, maps_dest: Path | None) -> list[Path]:
    found: list[Path] = []
    search_dirs = [
        tool_dir / "Log",
        tool_dir / "StringHash",
        tool_dir / "StringHashDumper_Output",
        game_dir / "Log",
        game_dir / "Extractor_Log",
        game_dir / "StringHash",
        game_dir / "StringHashDumper_Output",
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


def _migrate_to_data_dir(
    changed_files: set[Path],
    source_root: Path,
    dest_root: Path,
    extractor_base: Path,
    stop,
    progress,
) -> set[Path]:
    source_root = source_root.resolve()
    dest_root = dest_root.resolve()
    if source_root == dest_root:
        return changed_files

    dest_root.mkdir(parents=True, exist_ok=True)
    migrated: set[Path] = set()
    ordered = sorted(changed_files)
    total = len(ordered)
    for idx, src in enumerate(ordered, 1):
        check(stop)
        rel = src.relative_to(source_root)
        dst = (dest_root / rel).resolve()
        if not dst.is_relative_to(dest_root):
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
        if idx == 1 or idx == total or idx % 32 == 0:
            progress(idx, total, "正在归档解包数据至 ./data 目录")

    # Prune empty temporary directories left under game_dir/Extractor_Output
    if extractor_base.is_dir():
        for dirpath, dirnames, filenames in os.walk(extractor_base, topdown=False):
            if not dirnames and not filenames:
                try:
                    Path(dirpath).rmdir()
                except OSError:
                    pass
    return migrated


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

    extractor_base = game.parent / "Extractor_Output"
    staging_root = (job.staging or (extractor_base / archive.stem)).resolve()
    dest_root = job.root.resolve()

    old_staging = snapshot(staging_root, stop)
    old_base = snapshot(extractor_base, stop)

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

    log(
        "info",
        f"已启动动态提取：{game.name} → {archive.name}（完成后将自动归档至 {dest_root}）",
    )
    proc = subprocess.Popen(
        [str(tool), str(game.resolve())],
        cwd=tool.parent,
        stdin=subprocess.DEVNULL,
        env={**os.environ, "YUA_LEGACY_WIN32": "1"},
    )
    progress(0, 0, f"等待提取 {archive.name}")

    start = time.monotonic()
    tails: dict[Path, str] = {}
    extracted = False
    extracted_at = 0.0
    last_count = 0
    next_scan = start + 0.8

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
                            if "With Errors" in line:
                                log("warn", f"提取器报告部分条目异常（{finished_pkg}），将接管已成功写出的资源")
                            else:
                                log("success", f"检测到提取完成信号：{finished_pkg}")
                            extracted = True
                            if not extracted_at:
                                extracted_at = now_ts
                        elif "CxdecPeUnpacker.dll" in line and "code=126" in line:
                            raise RuntimeError(
                                "外部提取器缺少脱壳依赖模块 (CxdecPeUnpacker.dll)，请更新 tools/ 下的完整版提取器"
                            )
                except OSError:
                    continue

        if now_ts >= next_scan:
            cur_staging = snapshot(staging_root, stop)
            changed_count = sum(1 for p, v in cur_staging.items() if old_staging.get(p) != v)
            if changed_count == 0 and extractor_base.is_dir():
                cur_base = snapshot(extractor_base, stop)
                changed_count = sum(1 for p, v in cur_base.items() if old_base.get(p) != v)
            if changed_count > 0 and changed_count != last_count:
                last_count = changed_count
                progress(0, 0, f"{HANDOFF_READY}（已捕获 {changed_count} 个文件）")
            next_scan = now_ts + 1.2

        rc = proc.poll()
        manual_done = job.finished.is_set()
        auto_done = extracted and (now_ts - extracted_at >= 0.6)
        exited_done = rc is not None

        if manual_done or auto_done or exited_done:
            cur_staging = snapshot(staging_root, stop)
            changed = {p for p, v in cur_staging.items() if old_staging.get(p) != v}
            active_src_root = staging_root

            if not changed and extractor_base.is_dir():
                cur_base = snapshot(extractor_base, stop)
                alt_changed = {p for p, v in cur_base.items() if old_base.get(p) != v}
                if alt_changed:
                    subdirs = {
                        p.relative_to(extractor_base.resolve()).parts[0]
                        for p in alt_changed
                        if len(p.relative_to(extractor_base.resolve()).parts) > 1
                    }
                    if len(subdirs) == 1:
                        sub_name = next(iter(subdirs))
                        active_src_root = (extractor_base / sub_name).resolve()
                        dest_root = (dest_root.parent / sub_name).resolve()
                        job.root = dest_root
                    else:
                        active_src_root = extractor_base.resolve()
                    changed = {p for p in alt_changed if p.is_relative_to(active_src_root)}

            if not changed:
                if rc not in (None, 0):
                    raise RuntimeError(f"动态提取器异常退出（退出码 {rc}），未检测到新提取文件")
                raise ValueError(
                    "动态提取结束，但未在输出目录检测到新提取的立绘文件。"
                )

            migrated = _migrate_to_data_dir(
                changed, active_src_root, dest_root, extractor_base, stop, progress
            )
            job.root = dest_root

            if job.stringhash:
                maps_dir = (
                    (job.project_dir / "maps")
                    if getattr(job, "project_dir", None)
                    else (dest_root.parent.parent / "maps")
                )
                job.maps.extend(_collect_hash_maps(tool.parent, game.parent, maps_dir))

            log("success", f"已归档 {len(migrated)} 个解包文件至 {dest_root}")
            return migrated

        if now_ts - start > max(600, job.timeout * 10):
            raise TimeoutError("等待动态提取超时；若已有提取完成的目录，可直接拖入工作台打开")
        stop.wait(0.4)

from __future__ import annotations

from collections import Counter
from concurrent.futures import (
    FIRST_COMPLETED,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
    as_completed,
    wait,
)
from dataclasses import dataclass, field
import multiprocessing as mp
import os
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING

from .catalog import Names, catalog, parse_table
from .media import (
    Cancelled,
    cache_dir,
    cache_entry,
    check,
    decode,
    init_decoder,
    normalize,
    sniff,
)
from .plugins import available, load_adapter

if TYPE_CHECKING:
    from .decoders.advhd import Member


def auto_workers() -> int:
    cpu = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    count = min(32, max(1, cpu - 1))
    if os.name == "nt":
        import ctypes

        status = ctypes.create_string_buffer(64)
        ctypes.c_uint32.from_buffer(status).value = 64
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(status):
            free = ctypes.c_uint64.from_buffer(status, 16).value
            count = min(count, max(1, int(free // (512 * 1024**2))))
    return count


@dataclass
class Job:
    root: Path
    mode: str = "directory"
    maps: list[Path] = field(default_factory=list)
    workers: int = field(default_factory=auto_workers)
    timeout: int = 120
    cache: Path | None = None
    project_dir: Path | None = None
    staging: Path | None = None
    tool: str = ""
    tools_dir: str = ""
    containers: tuple[Path | Member, ...] = ()
    archive: Path | None = None
    game: Path | None = None
    stringhash: bool = True
    finished: Event = field(default_factory=Event)
    adapter: str = ""
    selected_file: Path | None = None
    included: set[Path] | None = None
    asset_mode: str = "sprite"
    reader_index: int = 0


def files(root: Path, stop):
    from .discovery import ignored

    if root.is_file():
        yield root
    elif root.is_dir():
        for base, dirs, names in os.walk(root):
            check(stop)
            base_path = Path(base)
            dirs[:] = sorted(
                d
                for d in dirs
                if not ignored(d, base_path / d)
                and not (base_path / d).is_symlink()
                and not getattr((base_path / d), "is_junction", lambda: False)()
            )
            for n in sorted(names):
                p = base_path / n
                if not p.is_symlink():
                    yield p


def intake(job: Job, stop, log, progress):
    if job.mode != "directory":
        from .plugins import select
        from .toolkit import prepare

        adapter = job.adapter or select(job.mode, job.archive)
        job.adapter = adapter
        if adapter not in available(job.mode):
            raise ValueError(f"没有找到 {job.mode} 模式的 Python 适配器：{adapter}")
        if not job.archive or not job.archive.is_file():
            raise ValueError("未找到目标封包")
        if adapter == "dynamic_kirikiri" and not job.tool:
            job.tool = str(
                prepare(
                    adapter,
                    stop,
                    progress,
                    extra_dir=job.tools_dir or None,
                )
            )
        selected = load_adapter(adapter)(job, stop, log, progress)
        check(stop)
        job.root = job.root.resolve()
        if selected is not None:
            selected = {Path(f).resolve() for f in selected}
            if any(not f.is_relative_to(job.root) or not f.is_file() for f in selected):
                raise ValueError("适配器返回了输出目录以外的文件或无效路径")
            return selected
    if not job.root.is_dir():
        raise ValueError("找不到输入目录")
    return None


def run(job: Job, stop, log, progress):
    job.root = job.root.resolve()
    if job.cache is None:
        job.cache = cache_dir(job.project_dir or job.root)
    job.cache = job.cache.resolve()
    if job.cache.is_relative_to(job.root) or job.root.is_relative_to(job.cache):
        raise ValueError("输入目录和转码缓存不能互相包含")
    if job.mode == "circus":
        from .decoders.circus import library

        return library(job, stop, log, progress)
    if job.mode == "g00":
        from .decoders.g00 import library

        return library(job, stop, log, progress)
    if job.mode == "bgi":
        from .decoders.bgi import library

        return library(job, stop, log, progress)
    if job.mode == "pna":
        from .decoders.advhd import library

        return library(job, stop, log, progress)
    if job.mode == "artemis":
        from .decoders.artemis import library

        return library(job, stop, log, progress)
    if job.mode == "fvp":
        from .decoders.fvp import library

        return library(job, stop, log, progress)
    if job.mode == "escude":
        from .decoders.escude import library

        return library(job, stop, log, progress)
    if job.mode == "npa":
        from .decoders.npa import library

        return library(job, stop, log, progress)
    if job.mode == "hypack":
        from .decoders.hypack import library

        return library(job, stop, log, progress)
    if job.mode == "pgd":
        from .decoders.pgd import library

        return library(job, stop, log, progress)
    if job.mode == "ext_decoder":
        from .api.v1 import translate_sheet_spec
        from .loader import MANAGER

        MANAGER.ensure_loaded()
        rec = MANAGER.records.get(job.adapter)
        if not rec or not rec.enabled or not 0 <= job.reader_index < len(rec.decoders):
            raise ValueError(f"未找到已启用的解码插件：{job.adapter}")
        ctx = MANAGER.make_context(
            rec,
            game_root=job.root if job.root.is_dir() else job.root.parent,
            selected_path=job.root,
            asset_mode=job.asset_mode,
            containers=tuple(Path(c) for c in job.containers if isinstance(c, (str, Path))),
            project_dir=job.project_dir,
            workers=job.workers,
            timeout=job.timeout,
            stop=stop,
            log=log,
            progress=progress,
        )
        specs = rec.decoders[job.reader_index].build_sheets(ctx)
        if not specs:
            raise ValueError(f"插件 {rec.manifest.name} 未返回任何可用画布")
        log("success", f"插件 {rec.manifest.name} 已加载 {len(specs)} 组画布")
        return [translate_sheet_spec(s) for s in specs]

    if job.mode == "ext_archive":
        from .loader import MANAGER

        MANAGER.ensure_loaded()
        rec = MANAGER.records.get(job.adapter)
        if not rec or not rec.enabled or not 0 <= job.reader_index < len(rec.archives):
            raise ValueError(f"未找到已启用的拆包插件：{job.adapter}")
        ctx = MANAGER.make_context(
            rec,
            game_root=job.root if job.root.is_dir() else job.root.parent,
            selected_path=job.root,
            asset_mode=job.asset_mode,
            containers=tuple(Path(c) for c in job.containers if isinstance(c, (str, Path))),
            project_dir=job.project_dir,
            workers=job.workers,
            timeout=job.timeout,
            stop=stop,
            log=log,
            progress=progress,
        )
        extracted = rec.archives[job.reader_index].extract_archive(ctx)
        check(stop)
        if isinstance(extracted, Path):
            job.root = extracted.resolve()
            job.mode = "directory"
        else:
            file_list = [Path(p).resolve() for p in extracted]
            job.root = ctx.unpacked_dir.resolve()
            job.included = set(file_list)
            job.mode = "directory"

    allowed = intake(job, stop, log, progress)
    job.root = job.root.resolve()
    if allowed is not None:
        job.included = allowed
    elif job.included is not None:
        allowed = job.included
    if job.selected_file is not None:
        allowed = {job.selected_file}

    progress(0, 0, "正在嗅探文件头与坐标表")
    imgs, tables, names, stats = [], [], Names(), Counter()

    def read_file(f: Path, external: bool = False):
        try:
            with f.open("rb") as h:
                head = h.read(1024)
                kind = sniff(head, f.suffix)
                if not external:
                    stats[kind] += 1
                if kind in {"TABLE", "TEXT"}:
                    if f.stat().st_size > 64 * 1024 * 1024:
                        log("warn", f"文本超过 64 MiB，已跳过：{f.name}")
                        return
                    s = decode(head + h.read())
                    if kind == "TABLE" and not external:
                        tables.append(parse_table(f, s))
                    elif kind == "TEXT":
                        names.read(s, f)
                elif not external and (
                    kind
                    in {
                        "TLG0",
                        "TLG5",
                        "TLG6",
                        "PNG",
                        "JPEG",
                        "WEBP",
                        "BMP",
                    }
                    or kind.startswith("EXTIMG:")
                ):
                    imgs.append((f, kind))
        except (OSError, ValueError, TypeError) as e:
            log("warn", f"{f.name}：{e}")

    for f in sorted(allowed) if allowed is not None else files(job.root, stop):
        check(stop)
        read_file(f)

    siblings = [job.root.parent / (job.root.name + ".alst")]
    if job.project_dir is not None:
        siblings.append(job.project_dir / "maps")
    if job.root.parent.name.casefold() == "unpacked":
        siblings.append(job.root.parent.parent / "maps")
    if job.mode != "dynamic" or job.stringhash:
        siblings.extend(
            [
                job.root.parent / "StringHash",
                job.root.parent / "StringHashDumper_Output",
                job.root.parent / "HashRestore_RecoveredNames.lst",
            ]
        )
        if job.root.parent.name.casefold() == "extractor_output":
            game_dir = job.root.parent.parent
            siblings.extend(
                [
                    game_dir / "StringHash",
                    game_dir / "StringHashDumper_Output",
                    game_dir / "HashRestore_RecoveredNames.lst",
                ]
            )
    for p in dict.fromkeys([*job.maps, *siblings]):
        if p in job.maps and not p.exists():
            log("warn", f"映射路径不存在：{p}")
            continue
        if not p.exists():
            continue
        for f in (p,) if p.is_file() else files(p, stop):
            check(stop)
            read_file(f, True)

    log(
        "info",
        "文件头统计：" + ", ".join(f"{k} {n}" for k, n in sorted(stats.items())),
    )
    if stats["PSB/PIMG"] or stats["MDF"]:
        log("warn", "检测到 PSB/PIMG 或 MDF 容器，当前仅还原独立位图与 TLG 图层。")
    if not imgs:
        raise ValueError(
            "未找到受支持的立绘图像（存档截图已自动跳过）。请拖入游戏安装目录、立绘封包或已解包图层目录。"
        )

    mined = names.verify_scripts(
        [f for f, _ in imgs] + [t.file for t in tables], tables, lambda: check(stop)
    )
    if mined:
        log("success", f"脚本明文摘要核验命中 {mined} 个文件")
    mapped = [k for k, v in names.mapping.items() if len(v) == 1]
    if mapped:
        log(
            "info",
            f"可用哈希映射：{sum(len(k) == 16 for k in mapped)} 个目录，{sum(len(k) >= 32 for k in mapped)} 个文件",
        )

    assets, failed, misses = [], 0, []
    progress(0, len(imgs), "检查解码缓存")
    with ThreadPoolExecutor(max_workers=min(8, job.workers)) as readers:
        reads = {
            readers.submit(cache_entry, f, job.cache, stop): (f, k) for f, k in imgs
        }
        for future in as_completed(reads):
            check(stop)
            f, k = reads[future]
            try:
                asset, png_path, thumb = future.result()
                if asset:
                    assets.append(asset)
                else:
                    misses.append((f, k, png_path, thumb))
            except OSError as e:
                failed += 1
                log("error", f"{f.name}：{e}")

    if misses:
        ctx = mp.get_context("spawn")
        signal = ctx.Event()
        workers = min(job.workers, len(misses), 61)
        with ProcessPoolExecutor(
            workers, mp_context=ctx, initializer=init_decoder, initargs=(signal,)
        ) as pool:
            pending = {}
            source = iter(misses)
            try:
                while True:
                    check(stop)
                    while (
                        len(pending) < workers * 2
                        and (task := next(source, None)) is not None
                    ):
                        pending[pool.submit(normalize, *task)] = task[0]
                    if not pending:
                        break
                    done, _ = wait(pending, timeout=0.12, return_when=FIRST_COMPLETED)
                    for future in done:
                        f = pending.pop(future)
                        try:
                            assets.append(future.result())
                        except Cancelled:
                            raise
                        except Exception as e:
                            failed += 1
                            log("error", f"{f.name}：{e}")
                    if done:
                        progress(len(assets) + failed, len(imgs), "正在并行解码图层")
            finally:
                signal.set()
                for future in pending:
                    future.cancel()

    if not assets:
        raise ValueError("没有成功解码任何图层图像，请展开日志查看详情")

    progress(0, 0, "正在对齐坐标表与拼装部件")
    sheets = catalog(job.root, assets, tables, names, lambda: check(stop), log)
    check(stop)
    log(
        "success",
        f"解码完成：{len(assets)} 张图层（失败 {failed}），{len(tables)} 张坐标表，{len(sheets)} 个画布",
    )
    return sheets

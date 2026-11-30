"""Offline auto-discovery for external native readers.

Searches `<app>/tools/` (portable release) and `../VNForge-tools/` (local source checkout).
Never downloads binaries at runtime.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import sys

from .media import check


@dataclass(frozen=True)
class ToolSpec:
    key: str
    label: str
    exe: str
    prefixes: tuple[str, ...]


PACKAGES: dict[str, ToolSpec] = {
    "dynamic_kirikiri": ToolSpec(
        key="dynamic_kirikiri",
        label="YuaExtract（KiriKiri 动态提取）",
        exe="YuaExtract.exe",
        prefixes=("YuaExtract", "yuaextract"),
    ),
    "static_cli": ToolSpec(
        key="static_cli",
        label="arc_unpacker（静态封包解包）",
        exe="arc_unpacker.exe",
        prefixes=("arc_unpacker", "arc-unpacker"),
    ),
}


def default_tools_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "tools"
    repo_root = Path(__file__).resolve().parents[1]
    sibling = repo_root.parent / "VNForge-tools"
    if sibling.is_dir():
        return sibling
    return repo_root / "tools"


def tool_roots(extra_dir: str | Path | None = None) -> list[Path]:
    candidates: list[Path] = []
    if extra_dir:
        candidates.append(Path(extra_dir).expanduser())
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / "tools")
        candidates.append(exe_dir)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "tools")
    repo_root = Path(__file__).resolve().parents[1]
    candidates.extend(
        [
            repo_root / "tools",
            repo_root.parent / "VNForge-tools",
            Path.cwd() / "tools",
            Path.home() / ".vnforge" / "tools",
        ]
    )
    unique: list[Path] = []
    seen: set[Path] = set()
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved not in seen:
            seen.add(resolved)
            unique.append(resolved)
    return unique


def _score_candidate(adapter: str, exe_path: Path, root_rank: int) -> tuple[int, int, int, str]:
    parent = exe_path.parent
    if adapter == "dynamic_kirikiri":
        dll_dir = parent / "CxdecExtractordll"
        has_core = int((dll_dir / "CxdecExtractor.dll").is_file())
        has_pe = int((dll_dir / "CxdecPeUnpacker.dll").is_file())
        not_local = int(not parent.name.lower().endswith("-local"))
        return (has_core + has_pe * 2, not_local, -root_rank, parent.name.lower())
    has_etc = int((parent / "etc").is_dir())
    return (has_etc, 1, -root_rank, parent.name.lower())


def probe_tool(
    adapter: str,
    custom_path: str | Path | None = None,
    extra_dir: str | Path | None = None,
) -> Path | None:
    if adapter not in PACKAGES:
        return None
    spec = PACKAGES[adapter]

    if custom_path:
        custom = Path(custom_path).expanduser()
        try:
            if custom.is_file():
                return custom.resolve()
            if custom.is_dir():
                direct = custom / spec.exe
                if direct.is_file():
                    return direct.resolve()
        except OSError:
            pass

    hits: list[tuple[tuple[int, int, int, str], Path]] = []
    roots = tool_roots(
        custom_path if custom_path and Path(custom_path).is_dir() else extra_dir
    )
    for rank, root in enumerate(roots):
        if not root.is_dir():
            continue
        direct = root / spec.exe
        if direct.is_file():
            hits.append((_score_candidate(adapter, direct, rank), direct))
        try:
            subdirs = [d for d in root.iterdir() if d.is_dir() and not d.is_symlink()]
        except OSError:
            continue
        for sub in subdirs:
            candidate = sub / spec.exe
            if candidate.is_file():
                hits.append((_score_candidate(adapter, candidate, rank), candidate))
    if not hits:
        return None
    hits.sort(key=lambda item: item[0], reverse=True)
    return hits[0][1]


def prepare(
    adapter: str,
    stop=None,
    progress=None,
    custom_path: str | Path | None = None,
    extra_dir: str | Path | None = None,
) -> Path:
    if os.name != "nt":
        raise ValueError("该外部解包工具仅支持 Windows")
    if stop is not None:
        check(stop)
    spec = PACKAGES[adapter]
    found = probe_tool(adapter, custom_path=custom_path, extra_dir=extra_dir)
    if found is not None and found.is_file():
        return found
    expected = default_tools_dir()
    raise ValueError(
        f"未找到 {spec.exe}，请放入 {expected} 或在右上角设置中指定路径。"
    )

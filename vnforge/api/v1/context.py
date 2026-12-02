"""Sandboxed execution context and Bridge CLI runner for VNForge API v1."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
import fnmatch
import json
import os
from pathlib import Path
import subprocess
from threading import Event
import time
from typing import Any

from ...media import Cancelled, sanitize_folder_name
from .model import FileImageSource, LayerSpec, SheetSpec, VariantSpec

CancelledError = Cancelled


@dataclass(frozen=True)
class BridgeResult:
    """Result returned by PluginContext.run_bridge()."""

    returncode: int
    stdout_lines: tuple[str, ...]
    payload: dict[str, Any] = field(default_factory=dict)


def _kill_process_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=5,
            )
            return
        except Exception:
            pass
    try:
        proc.kill()
    except OSError:
        pass


@dataclass
class PluginContext:
    """Host-provided sandboxed capabilities injected into every API v1 hook call.

    New capabilities in API 1.x are always added as properties/methods on this class
    with safe defaults so existing plugin method signatures never break.
    """

    plugin_id: str
    plugin_dir: Path
    game_root: Path
    selected_path: Path
    asset_mode: str = "sprite"
    containers: tuple[Path, ...] = ()
    workers: int = 4
    timeout: int = 180
    _project_dir: Path | None = field(default=None, repr=False)
    _shared_dir: Path | None = field(default=None, repr=False)
    _stop: Event = field(default_factory=Event, repr=False)
    _log_fn: Callable[[str, str], None] = field(default=lambda _k, _m: None, repr=False)
    _progress_fn: Callable[[int, int, str], None] = field(
        default=lambda _c, _t, _m: None, repr=False
    )
    _settings: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @property
    def work_dir(self) -> Path:
        base = self._plugin_data_root / "work"
        base.mkdir(parents=True, exist_ok=True)
        return base

    @property
    def cache_dir(self) -> Path:
        base = self._plugin_data_root / "cache"
        base.mkdir(parents=True, exist_ok=True)
        return base

    @property
    def unpacked_dir(self) -> Path:
        base = self._plugin_data_root / "unpacked"
        base.mkdir(parents=True, exist_ok=True)
        return base

    @property
    def shared_cache_dir(self) -> Path:
        if self._shared_dir is not None:
            base = self._shared_dir / sanitize_folder_name(self.plugin_id)
        else:
            base = self._plugin_data_root / "_shared"
        base.mkdir(parents=True, exist_ok=True)
        return base

    @property
    def _plugin_data_root(self) -> Path:
        if self._project_dir is not None:
            return self._project_dir / "plugins" / sanitize_folder_name(self.plugin_id)
        from ...media import project_data_dir

        return (
            project_data_dir(self.game_root)
            / "plugins"
            / sanitize_folder_name(self.plugin_id)
        )

    def check_cancel(self) -> None:
        """Raise CancelledError immediately if the user requested cancellation."""
        if self._stop.is_set():
            raise CancelledError()

    def log(self, level: str, message: str) -> None:
        """Write a message ('info' | 'warn' | 'error' | 'success') to the studio log drawer."""
        self._log_fn(level, str(message))

    def progress(self, current: int, total: int, message: str) -> None:
        """Update the studio status bar and progress meter."""
        self._progress_fn(int(current), int(total), str(message))

    def get_setting(self, key: str, default: Any = None) -> Any:
        """Read a declarative plugin setting value configured by the user."""
        return self._settings.get(key, default)

    def read_head(self, path: Path, size: int = 64) -> bytes:
        """Safely read up to ``size`` leading bytes from ``path``."""
        try:
            with Path(path).open("rb") as f:
                return f.read(size)
        except OSError:
            return b""

    def iter_files(
        self,
        globs: Sequence[str] | None = None,
        *,
        max_depth: int = 4,
    ) -> Iterator[Path]:
        """Safely iterate files under ``game_root`` (skipping save folders, symlinks, and caches)."""
        from ...discovery import ignored

        root = self.game_root
        if root.is_file():
            if not globs or any(fnmatch.fnmatch(root.name.lower(), g.lower()) for g in globs):
                yield root
            return
        if not root.is_dir():
            return

        root_parts = len(root.parts)
        for base, dirs, names in os.walk(root):
            self.check_cancel()
            bp = Path(base)
            depth = len(bp.parts) - root_parts
            if depth >= max_depth:
                dirs[:] = []
            else:
                dirs[:] = sorted(
                    d
                    for d in dirs
                    if not ignored(d, bp / d)
                    and not (bp / d).is_symlink()
                    and not getattr((bp / d), "is_junction", lambda: False)()
                )
            for n in sorted(names):
                fp = bp / n
                if fp.is_symlink():
                    continue
                if globs:
                    rel_posix = fp.relative_to(root).as_posix().lower()
                    nl = n.lower()
                    if not any(
                        fnmatch.fnmatch(nl, g.lower()) or fnmatch.fnmatch(rel_posix, g.lower())
                        for g in globs
                    ):
                        continue
                yield fp

    def run_bridge(
        self,
        executable: str | Path,
        args: Sequence[str | Path],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: int | None = None,
    ) -> BridgeResult:
        """Execute an isolated CLI bridge subprocess with JSONL progress streaming & tree cleanup."""
        self.check_cancel()
        exe_path = Path(executable)
        if not exe_path.is_absolute():
            exe_path = (self.plugin_dir / exe_path).resolve()
        if not exe_path.is_file():
            raise FileNotFoundError(f"找不到桥接程序：{exe_path.name}")

        cmd = [str(exe_path), *(str(a) for a in args)]
        merged_env = {**os.environ, **(dict(env) if env else {})}
        max_wait = timeout if timeout is not None else self.timeout
        deadline = time.monotonic() + max(5, max_wait)

        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd or self.plugin_dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=merged_env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

        lines: list[str] = []
        last_payload: dict[str, Any] = {}
        try:
            assert proc.stdout is not None
            # Read line-by-line on a helper thread so cancel/timeout stays responsive
            from queue import Empty, Queue
            from threading import Thread

            q: Queue[str | None] = Queue()

            def _reader() -> None:
                try:
                    for raw_line in proc.stdout:
                        q.put(raw_line)
                finally:
                    q.put(None)

            Thread(target=_reader, daemon=True).start()
            eof = False
            while not eof:
                self.check_cancel()
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"{exe_path.name} 执行超时（{max_wait} 秒）")
                try:
                    item = q.get(timeout=0.1)
                except Empty:
                    continue
                if item is None:
                    eof = True
                    break
                line = item.strip()
                if not line:
                    continue
                lines.append(line)
                if len(lines) > 400:
                    lines = lines[-200:]
                if line.startswith("{") and line.endswith("}"):
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(msg, dict):
                        mtype = msg.get("type") or msg.get("event")
                        if mtype == "progress":
                            self.progress(
                                int(msg.get("current", 0)),
                                int(msg.get("total", 0)),
                                str(msg.get("message", "")),
                            )
                        elif mtype == "log":
                            self.log(
                                str(msg.get("level", "info")),
                                str(msg.get("message", "")),
                            )
                        elif mtype == "result":
                            last_payload = msg
                        else:
                            last_payload = msg

            proc.wait(timeout=3)
            if proc.returncode != 0:
                tail = "\n".join(lines[-8:])
                raise RuntimeError(f"{exe_path.name} 退出码 {proc.returncode}：{tail}")
            return BridgeResult(
                returncode=proc.returncode,
                stdout_lines=tuple(lines),
                payload=last_payload,
            )
        finally:
            _kill_process_tree(proc)

    def load_bridge_manifest(self, manifest_path: Path) -> list[SheetSpec]:
        """Parse a Bridge Protocol v1 ``manifest.json`` file into ``list[SheetSpec]``."""
        mpath = Path(manifest_path)
        if not mpath.is_file():
            raise FileNotFoundError(f"未找到桥接产物清单：{mpath}")
        base_dir = mpath.parent
        data = json.loads(mpath.read_text(encoding="utf-8"))

        def _parse_layer(raw_l: dict[str, Any], rank: int) -> LayerSpec:
            img_rel = str(raw_l["file"])
            img_path = (base_dir / img_rel).resolve()
            if not img_path.is_relative_to(base_dir.resolve()):
                raise ValueError(f"桥接清单包含越界图像路径：{img_rel}")
            raw_sz = raw_l.get("size")
            sz = (int(raw_sz[0]), int(raw_sz[1])) if raw_sz and len(raw_sz) == 2 else (0, 0)
            grp = raw_l.get("group", ["原图"])
            grp_tuple = (str(grp),) if isinstance(grp, str) else tuple(str(x) for x in grp)
            fbox_raw = raw_l.get("focus_box")
            fbox = tuple(int(v) for v in fbox_raw) if fbox_raw and len(fbox_raw) == 4 else None
            return LayerSpec(
                name=str(raw_l.get("name") or img_path.stem),
                source=FileImageSource(img_path, sz),
                group=grp_tuple or ("原图",),
                x=int(raw_l.get("x", 0)),
                y=int(raw_l.get("y", 0)),
                opacity=max(0, min(255, int(raw_l.get("opacity", 255)))),
                visible=bool(raw_l.get("visible", True)),
                replace=bool(raw_l.get("replace", False)),
                rank=int(raw_l.get("rank", rank)),
                match=str(raw_l.get("match", "精确")),
                focus_box=fbox,  # type: ignore[arg-type]
            )

        def _parse_sheet(raw_s: dict[str, Any]) -> SheetSpec:
            cw, ch = int(raw_s["size"][0]), int(raw_s["size"][1])
            layers = [
                _parse_layer(rl, idx)
                for idx, rl in enumerate(raw_s.get("layers", ()))
            ]
            variants = [
                VariantSpec(
                    outfit=str(rv.get("outfit", "默认")),
                    scale=str(rv.get("scale", "标准")),
                    sheet=_parse_sheet(rv["sheet"]),
                )
                for rv in raw_s.get("variants", ())
                if "sheet" in rv
            ]
            if not layers and variants:
                v0 = variants[0].sheet
                layers = list(v0.layers)
                cw, ch = v0.size
            return SheetSpec(
                character=str(raw_s.get("character", "角色")),
                name=str(raw_s.get("name", "姿态")),
                size=(cw, ch),
                layers=layers,
                source=base_dir / str(raw_s.get("name", "sheet")),
                variants=variants,
            )

        return [_parse_sheet(item) for item in data.get("sheets", ())]

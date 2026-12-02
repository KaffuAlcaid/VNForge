"""Forge-style plugin discovery, validation, settings binding, and dual-mode execution."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
import fnmatch
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sys
from threading import Event
from typing import Any

from PySide6.QtCore import QSettings

from .api.v1 import (
    ArchivePlugin,
    DecoderPlugin,
    ExporterPlugin,
    ImageCodecPlugin,
    PluginBase,
    PluginContext,
    ProbeResult,
    SheetSpec,
    check_api_compatibility,
    plugins as _v1_plugins_mod,
)
from .media import app_dir, data_root

PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")


def plugins_root() -> Path:
    return app_dir() / "plugins"


def _settings_store() -> QSettings:
    ini_path = data_root() / "settings.ini"
    ini_path.parent.mkdir(parents=True, exist_ok=True)
    return QSettings(str(ini_path), QSettings.Format.IniFormat)


@dataclass(frozen=True)
class SettingField:
    key: str
    label: str
    kind: str = "string"  # bool | int | select | file | dir | string
    default: Any = ""
    options: tuple[str, ...] = ()
    file_filter: str = "所有文件 (*)"
    description: str = ""


@dataclass(frozen=True)
class PluginManifest:
    schema: int
    id: str
    name: str
    version: str
    runtime: str  # "python" | "bridge"
    min_api: str = "1.0"
    author: str = ""
    description: str = ""
    homepage: str = ""
    license: str = ""
    entry: tuple[str, ...] = ("__init__.py",)
    bridge_kind: str = "decoder"  # "decoder" | "archive"
    asset_modes: tuple[str, ...] = ("sprite", "cg")
    match_globs: tuple[str, ...] = ()
    match_extensions: tuple[str, ...] = ()
    timeout: int = 240
    settings: tuple[SettingField, ...] = ()


def parse_plugin_manifest(manifest_file: Path) -> PluginManifest:
    raw = json.loads(manifest_file.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("plugin.json 顶层必须是 JSON 对象")
    schema = int(raw.get("schema", 1))
    if schema != 1:
        raise ValueError(f"暂不支持的 plugin.json schema 版本：{schema}")

    pid = str(raw.get("id", "")).strip()
    if not PLUGIN_ID_RE.fullmatch(pid):
        raise ValueError(
            f"插件 id {pid!r} 不合法（需为 2~64 位小写字母、数字、连字符或下划线）"
        )
    name = str(raw.get("name", "")).strip() or pid
    version = str(raw.get("version", "0.1.0")).strip()
    runtime = str(raw.get("runtime", "python")).strip().lower()
    if runtime not in ("python", "bridge"):
        raise ValueError(f"未知插件 runtime 类型：{runtime!r}（应为 'python' 或 'bridge'）")

    raw_entry = raw.get("entry")
    if isinstance(raw_entry, dict):
        cmd_val = raw_entry.get("command") or raw_entry.get("file") or "__init__.py"
        timeout = int(raw_entry.get("timeout", raw.get("timeout", 240)))
    else:
        cmd_val = raw_entry or ("__init__.py" if runtime == "python" else "")
        timeout = int(raw.get("timeout", 240))

    if isinstance(cmd_val, str):
        entry = (cmd_val,) if cmd_val else ()
    elif isinstance(cmd_val, list):
        entry = tuple(str(x) for x in cmd_val if str(x).strip())
    else:
        entry = ()
    if not entry:
        raise ValueError("plugin.json 缺少有效的 entry 入口声明")

    match_obj = raw.get("match") if isinstance(raw.get("match"), dict) else {}
    globs = tuple(str(g) for g in match_obj.get("globs", raw.get("globs", ())))
    exts = tuple(
        ("." + str(e).lstrip(".")).lower()
        for e in match_obj.get("extensions", raw.get("extensions", ()))
        if str(e).strip()
    )

    modes_raw = raw.get("asset_modes", ("sprite", "cg"))
    modes = tuple(str(m) for m in modes_raw if m in ("sprite", "cg")) or ("sprite", "cg")

    fields: list[SettingField] = []
    for item in raw.get("settings", ()):
        if not isinstance(item, dict) or not item.get("key"):
            continue
        k = str(item["key"]).strip()
        kind = str(item.get("type", "string")).strip().lower()
        if kind == "boolean":
            kind = "bool"
        elif kind == "integer":
            kind = "int"
        elif kind == "directory":
            kind = "dir"
        fields.append(
            SettingField(
                key=k,
                label=str(item.get("label") or k),
                kind=kind,
                default=item.get("default", False if kind == "bool" else (0 if kind == "int" else "")),
                options=tuple(str(o) for o in item.get("options", ())),
                file_filter=str(item.get("filter", "所有文件 (*)")),
                description=str(item.get("description", "")),
            )
        )

    return PluginManifest(
        schema=schema,
        id=pid,
        name=name,
        version=version,
        runtime=runtime,
        min_api=str(raw.get("min_api", raw.get("api_version", "1.0"))).strip(),
        author=str(raw.get("author", "")).strip(),
        description=str(raw.get("description", "")).strip(),
        homepage=str(raw.get("homepage", raw.get("upstream", ""))).strip(),
        license=str(raw.get("license", "")).strip(),
        entry=entry,
        bridge_kind=str(raw.get("bridge_kind", "decoder")).strip().lower(),
        asset_modes=modes,
        match_globs=globs,
        match_extensions=exts,
        timeout=max(10, min(3600, timeout)),
        settings=tuple(fields),
    )


def _declarative_match_passes(manifest: PluginManifest, target: Path) -> bool:
    if not manifest.match_globs and not manifest.match_extensions:
        return True
    if target.is_file():
        if manifest.match_extensions and target.suffix.lower() in manifest.match_extensions:
            return True
        if manifest.match_globs and any(
            fnmatch.fnmatch(target.name.lower(), g.lower()) for g in manifest.match_globs
        ):
            return True
        return False
    if not target.is_dir():
        return False
    for g in manifest.match_globs:
        try:
            if next(target.glob(g), None) is not None:
                return True
        except OSError:
            continue
    if manifest.match_extensions:
        try:
            for child in target.iterdir():
                if child.is_file() and child.suffix.lower() in manifest.match_extensions:
                    return True
        except OSError:
            pass
    return False


def _target_fingerprint(target: Path, settings: dict[str, Any]) -> str:
    h = hashlib.sha256()
    h.update(json.dumps(settings, sort_keys=True, default=str).encode("utf-8"))
    if target.is_file():
        st = target.stat()
        h.update(f"F:{target.name}:{st.st_size}:{st.st_mtime_ns}".encode("utf-8"))
    elif target.is_dir():
        count = 0
        for root, dirs, names in os.walk(target):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))[:16]
            for n in sorted(names):
                p = Path(root) / n
                try:
                    st = p.stat()
                except OSError:
                    continue
                h.update(f"{n}:{st.st_size}:{st.st_mtime_ns};".encode("utf-8"))
                count += 1
                if count >= 250:
                    break
            if count >= 250:
                break
    return h.hexdigest()[:24]


def _bridge_command(folder: Path, entry: tuple[str, ...]) -> tuple[Path, list[str]]:
    first, *args = entry
    candidate = folder / first
    if candidate.is_file():
        return candidate, args
    if first.lower() in ("py", "python"):
        if (first.lower() == "py" and args and args[0].startswith("-3")) or getattr(sys, "frozen", False):
            launcher = shutil.which("py.exe")
            if not launcher:
                raise FileNotFoundError("示例桥接脚本需要 Windows Python 启动器与 Python 3.13")
            return Path(launcher), args if args and args[0].startswith("-3") else ["-3.13", *args]
        return Path(sys.executable), args
    return candidate, args


class _BridgeDecoderWrapper(DecoderPlugin):
    def __init__(self, manifest: PluginManifest, folder: Path):
        self.manifest = manifest
        self.folder = folder
        self.id = manifest.id
        self.name = manifest.name
        self.version = manifest.version
        self.asset_modes = manifest.asset_modes

    def _exe_and_prefix(self) -> tuple[Path, list[str]]:
        return _bridge_command(self.folder, self.manifest.entry)

    def probe(self, ctx: PluginContext) -> ProbeResult | None:
        if ctx.asset_mode not in self.manifest.asset_modes:
            return None
        if not _declarative_match_passes(self.manifest, ctx.selected_path):
            return None
        exe, prefix = self._exe_and_prefix()
        try:
            res = ctx.run_bridge(
                exe,
                [*prefix, "probe", "--input", ctx.selected_path, "--mode", ctx.asset_mode],
                timeout=min(15, self.manifest.timeout),
            )
        except Exception:
            return None
        pl = res.payload
        if not pl and res.stdout_lines:
            try:
                pl = json.loads(res.stdout_lines[-1])
            except ValueError:
                pl = {}
        if not pl.get("matched", False) and int(pl.get("score", 0)) <= 0:
            return None
        score = max(1, min(100, int(pl.get("score", 80))))
        return ProbeResult(score=score, label=str(pl.get("label") or self.manifest.name))

    def build_sheets(self, ctx: PluginContext) -> Sequence[SheetSpec]:
        fp = _target_fingerprint(ctx.selected_path, dict(ctx._settings))
        out_dir = ctx.cache_dir / f"{ctx.asset_mode}_{fp}"
        manifest_json = out_dir / "manifest.json"
        if manifest_json.is_file():
            ctx.log("info", f"命中插件渲染缓存：{self.manifest.name}")
            return ctx.load_bridge_manifest(manifest_json)

        out_dir.mkdir(parents=True, exist_ok=True)
        settings_file = ctx.work_dir / f"settings_{ctx.asset_mode}.json"
        settings_file.write_text(
            json.dumps(dict(ctx._settings), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        exe, prefix = self._exe_and_prefix()
        ctx.run_bridge(
            exe,
            [
                *prefix,
                "extract",
                "--input",
                ctx.selected_path,
                "--mode",
                ctx.asset_mode,
                "--out",
                out_dir,
                "--settings",
                settings_file,
            ],
            timeout=self.manifest.timeout,
        )
        return ctx.load_bridge_manifest(manifest_json)


class _BridgeArchiveWrapper(ArchivePlugin):
    def __init__(self, manifest: PluginManifest, folder: Path):
        self.manifest = manifest
        self.folder = folder
        self.id = manifest.id
        self.name = manifest.name
        self.version = manifest.version
        self.asset_modes = manifest.asset_modes

    def _exe_and_prefix(self) -> tuple[Path, list[str]]:
        return _bridge_command(self.folder, self.manifest.entry)

    def probe_archive(self, ctx: PluginContext) -> ProbeResult | None:
        if ctx.asset_mode not in self.manifest.asset_modes:
            return None
        if not _declarative_match_passes(self.manifest, ctx.selected_path):
            return None
        exe, prefix = self._exe_and_prefix()
        try:
            res = ctx.run_bridge(
                exe,
                [*prefix, "probe", "--input", ctx.selected_path, "--mode", ctx.asset_mode],
                timeout=min(15, self.manifest.timeout),
            )
        except Exception:
            return None
        pl = res.payload
        if not pl.get("matched", False) and int(pl.get("score", 0)) <= 0:
            return None
        return ProbeResult(
            score=max(1, min(100, int(pl.get("score", 75)))),
            label=str(pl.get("label") or self.manifest.name),
        )

    def extract_archive(self, ctx: PluginContext) -> Path:
        fp = _target_fingerprint(ctx.selected_path, dict(ctx._settings))
        dst = ctx.unpacked_dir / f"{ctx.asset_mode}_{fp}"
        marker = dst / ".vnforge_done"
        if marker.is_file():
            return dst
        dst.mkdir(parents=True, exist_ok=True)
        exe, prefix = self._exe_and_prefix()
        ctx.run_bridge(
            exe,
            [
                *prefix,
                "extract",
                "--input",
                ctx.selected_path,
                "--mode",
                ctx.asset_mode,
                "--out",
                dst,
            ],
            timeout=self.manifest.timeout,
        )
        marker.write_text("ok", encoding="utf-8")
        return dst


@dataclass
class PluginRecord:
    manifest: PluginManifest
    folder: Path
    enabled: bool = True
    compatible: bool = True
    error: str = ""
    decoders: list[DecoderPlugin] = field(default_factory=list)
    archives: list[ArchivePlugin] = field(default_factory=list)
    codecs: list[ImageCodecPlugin] = field(default_factory=list)
    exporters: list[ExporterPlugin] = field(default_factory=list)


class PluginManager:
    """Central Forge-style plugin registry and lifecycle dispatcher."""

    def __init__(self) -> None:
        self.records: dict[str, PluginRecord] = {}
        self._loaded = False

    def candidate_dirs(self) -> list[Path]:
        dirs: list[Path] = []
        extra = os.environ.get("VNFORGE_EXTRA_PLUGINS", "").strip()
        if extra:
            for raw in extra.split(os.pathsep):
                p = Path(raw).resolve()
                if (p / "plugin.json").is_file():
                    dirs.append(p)
                elif p.is_dir():
                    dirs.extend(
                        sorted(c for c in p.iterdir() if c.is_dir() and (c / "plugin.json").is_file())
                    )
        root = plugins_root()
        if root.is_dir():
            for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
                if child.is_dir() and not child.name.startswith((".", "_")) and (child / "plugin.json").is_file():
                    dirs.append(child)
        return dirs

    def is_enabled(self, plugin_id: str) -> bool:
        st = _settings_store()
        val = st.value(f"plugins_enabled/{plugin_id}", "1", type=str)
        return str(val) != "0"

    def set_enabled(self, plugin_id: str, enabled: bool) -> None:
        st = _settings_store()
        st.setValue(f"plugins_enabled/{plugin_id}", "1" if enabled else "0")
        st.sync()
        if plugin_id in self.records:
            self.records[plugin_id].enabled = enabled
            if enabled and not (
                self.records[plugin_id].decoders
                or self.records[plugin_id].archives
                or self.records[plugin_id].codecs
                or self.records[plugin_id].exporters
            ):
                self.reload()

    def get_plugin_settings(self, manifest: PluginManifest) -> dict[str, Any]:
        st = _settings_store()
        out: dict[str, Any] = {}
        for f in manifest.settings:
            raw = st.value(f"plugin.{manifest.id}/{f.key}", None)
            if raw is None:
                out[f.key] = f.default
                continue
            if f.kind == "bool":
                out[f.key] = str(raw).lower() in ("1", "true", "yes")
            elif f.kind == "int":
                try:
                    out[f.key] = int(raw)
                except ValueError:
                    out[f.key] = int(f.default or 0)
            else:
                out[f.key] = str(raw)
        return out

    def save_plugin_settings(self, plugin_id: str, values: dict[str, Any]) -> None:
        st = _settings_store()
        for k, v in values.items():
            if isinstance(v, bool):
                st.setValue(f"plugin.{plugin_id}/{k}", "1" if v else "0")
            else:
                st.setValue(f"plugin.{plugin_id}/{k}", str(v))
        st.sync()

    def ensure_loaded(self) -> None:
        if not self._loaded:
            self.reload()

    def reload(self) -> dict[str, PluginRecord]:
        self._loaded = True
        new_records: dict[str, PluginRecord] = {}
        for folder in self.candidate_dirs():
            mfile = folder / "plugin.json"
            try:
                manifest = parse_plugin_manifest(mfile)
            except Exception as e:
                bad_id = folder.name.lower()
                new_records[bad_id] = PluginRecord(
                    manifest=PluginManifest(
                        schema=1,
                        id=bad_id,
                        name=folder.name,
                        version="?",
                        runtime="python",
                    ),
                    folder=folder,
                    enabled=False,
                    compatible=False,
                    error=f"清单解析失败：{e}",
                )
                continue

            if manifest.id in new_records:
                continue  # Explicit development directories are scanned before installed copies.
            enabled = self.is_enabled(manifest.id)
            ok, reason = check_api_compatibility(manifest.min_api)
            rec = PluginRecord(
                manifest=manifest,
                folder=folder,
                enabled=enabled,
                compatible=ok,
                error="" if ok else reason,
            )
            new_records[manifest.id] = rec
            if not ok or not enabled:
                continue

            try:
                self._instantiate_record(rec)
            except Exception as e:
                rec.error = str(e)

        self.records = new_records
        return self.records

    def _instantiate_record(self, rec: PluginRecord) -> None:
        m = rec.manifest
        if m.runtime == "bridge":
            if m.bridge_kind == "archive":
                rec.archives.append(_BridgeArchiveWrapper(m, rec.folder))
            else:
                rec.decoders.append(_BridgeDecoderWrapper(m, rec.folder))
            return

        entry_rel = m.entry[0]
        entry_file = (rec.folder / entry_rel).resolve()
        if not entry_file.is_file():
            raise FileNotFoundError(f"找不到 Python 入口文件：{entry_rel}")

        mod_name = f"vnforge_ext_{re.sub(r'[^a-zA-Z0-9_]', '_', m.id)}"
        for name in tuple(sys.modules):
            if name.startswith(mod_name + "."):
                del sys.modules[name]
        bucket: list[type[PluginBase]] = []
        prev_bucket = _v1_plugins_mod._ACTIVE_BUCKET
        _v1_plugins_mod._ACTIVE_BUCKET = bucket
        added_sys_path = False
        parent_str = str(rec.folder)
        if parent_str not in sys.path:
            sys.path.insert(0, parent_str)
            added_sys_path = True
        try:
            spec = importlib.util.spec_from_file_location(
                mod_name,
                entry_file,
                submodule_search_locations=[str(rec.folder)],
            )
            if spec is None or spec.loader is None:
                raise ImportError(f"无法创建模块加载器：{entry_file}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = module
            spec.loader.exec_module(module)
        finally:
            _v1_plugins_mod._ACTIVE_BUCKET = prev_bucket
            if added_sys_path and parent_str in sys.path:
                sys.path.remove(parent_str)

        if not bucket:
            for obj in vars(module).values():
                if (
                    isinstance(obj, type)
                    and issubclass(obj, PluginBase)
                    and getattr(obj, "__vnforge_registered__", False)
                    and obj not in bucket
                ):
                    bucket.append(obj)

        if not bucket:
            raise ValueError("插件未通过 @register_plugin 注册任何扩展类")

        for cls in bucket:
            inst = cls()
            if not inst.id:
                inst.id = m.id
            if not inst.name:
                inst.name = m.name
            inst.version = m.version
            if isinstance(inst, DecoderPlugin):
                rec.decoders.append(inst)
            if isinstance(inst, ArchivePlugin):
                rec.archives.append(inst)
            if isinstance(inst, ImageCodecPlugin):
                rec.codecs.append(inst)
            if isinstance(inst, ExporterPlugin):
                rec.exporters.append(inst)

    def make_context(
        self,
        rec: PluginRecord,
        *,
        game_root: Path,
        selected_path: Path,
        asset_mode: str = "sprite",
        containers: tuple[Path, ...] = (),
        project_dir: Path | None = None,
        workers: int = 4,
        timeout: int | None = None,
        stop: Event | None = None,
        log=lambda _k, _m: None,
        progress=lambda _c, _t, _m: None,
    ) -> PluginContext:
        return PluginContext(
            plugin_id=rec.manifest.id,
            plugin_dir=rec.folder,
            game_root=game_root,
            selected_path=selected_path,
            asset_mode=asset_mode,
            containers=containers,
            workers=workers,
            timeout=timeout if timeout is not None else rec.manifest.timeout,
            _project_dir=project_dir,
            _shared_dir=data_root() / "_shared" / "plugins",
            _stop=stop or Event(),
            _log_fn=log,
            _progress_fn=progress,
            _settings=self.get_plugin_settings(rec.manifest),
        )

    def probe_best(
        self,
        target: Path,
        asset_mode: str,
        stop: Event,
        *,
        min_score: int = 1,
    ) -> tuple[str, PluginRecord, DecoderPlugin | ArchivePlugin, ProbeResult] | None:
        """Run probe() across all enabled DecoderPlugins and ArchivePlugins and return top bid."""
        self.ensure_loaded()
        best: tuple[int, str, PluginRecord, DecoderPlugin | ArchivePlugin, ProbeResult] | None = None
        game_root = target if target.is_dir() else target.parent

        for rec in self.records.values():
            if not (rec.enabled and rec.compatible and not rec.error):
                continue
            if asset_mode not in rec.manifest.asset_modes:
                continue
            if not _declarative_match_passes(rec.manifest, target):
                continue
            ctx = self.make_context(
                rec,
                game_root=game_root,
                selected_path=target,
                asset_mode=asset_mode,
                stop=stop,
            )
            for dec in rec.decoders:
                if asset_mode not in getattr(dec, "asset_modes", ("sprite", "cg")):
                    continue
                try:
                    res = dec.probe(ctx)
                except Exception:
                    continue
                if res and res.score >= min_score:
                    if best is None or res.score > best[0]:
                        best = (res.score, "ext_decoder", rec, dec, res)
            for arc in rec.archives:
                if asset_mode not in getattr(arc, "asset_modes", ("sprite", "cg")):
                    continue
                try:
                    res = arc.probe_archive(ctx)
                except Exception:
                    continue
                if res and res.score >= min_score:
                    if best is None or res.score > best[0]:
                        best = (res.score, "ext_archive", rec, arc, res)

        if best is None:
            return None
        return best[1], best[2], best[3], best[4]

    def sniff_custom_image(self, head: bytes, suffix: str) -> str | None:
        self.ensure_loaded()
        suf = suffix.lower()
        for rec in self.records.values():
            if not (rec.enabled and rec.compatible and not rec.error):
                continue
            for codec in rec.codecs:
                if codec.extensions and suf not in [e.lower() for e in codec.extensions]:
                    continue
                try:
                    tag = codec.sniff_image(head, suf)
                except Exception:
                    continue
                if tag:
                    return f"EXTIMG:{rec.manifest.id}:{tag}"
        return None

    def decode_custom_image(self, file_path: Path, kind_tag: str, stop: Event):
        self.ensure_loaded()
        _, pid, _sub = kind_tag.split(":", 2)
        rec = self.records.get(pid)
        if not rec or not rec.codecs:
            raise ValueError(f"找不到图像解码插件：{pid}")
        ctx = self.make_context(
            rec,
            game_root=file_path.parent,
            selected_path=file_path,
            stop=stop,
        )
        with file_path.open("rb") as stream:
            return rec.codecs[0].decode_image(stream, ctx).convert("RGBA")

    def active_exporters(self) -> list[tuple[PluginRecord, ExporterPlugin]]:
        self.ensure_loaded()
        out: list[tuple[PluginRecord, ExporterPlugin]] = []
        for rec in self.records.values():
            if rec.enabled and rec.compatible and not rec.error:
                for exp in rec.exporters:
                    out.append((rec, exp))
        return out


MANAGER = PluginManager()

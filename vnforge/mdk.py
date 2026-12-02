"""VNForge 插件开发命令，不创建 QApplication。"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path, PureWindowsPath
import re
import sys
import tempfile
from threading import Event
from time import perf_counter
import zipfile

from .api.v1 import API_VERSION_STR, check_api_compatibility
from .api.v1.utils import sha256_file
from .loader import MANAGER, PLUGIN_ID_RE, PluginManager, PluginRecord, parse_plugin_manifest


_DECODER = '''from vnforge.api.v1 import (
    DecoderPlugin, FileImageSource, LayerSpec, ProbeResult, SheetSpec, register_plugin,
)


@register_plugin
class SpriteDecoder(DecoderPlugin):
    def probe(self, ctx):
        p = self._image(ctx)
        if p and ctx.read_head(p, 8) == bytes.fromhex("89504e470d0a1a0a"):
            return ProbeResult(95, "示例立绘", (p,))
        return None

    @staticmethod
    def _image(ctx):
        p = ctx.selected_path
        return p if p.is_file() and p.suffix.lower() == ".vnfsprite" else next(
            iter(sorted(p.glob("*.vnfsprite"))), None)

    def build_sheets(self, ctx):
        ctx.check_cancel()
        image = FileImageSource(self._image(ctx))
        layer = LayerSpec("原图", image)
        return [SheetSpec(ctx.get_setting("character", "示例角色"),
                          image.path.stem, image.size, [layer], source=image.path)]
'''

_BRIDGE = '''import argparse
import json
from pathlib import Path
import shutil


def emit(**message):
    print(json.dumps(message, ensure_ascii=True), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["probe", "extract"])
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--mode", choices=["sprite", "cg"], required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--settings", type=Path)
    args = parser.parse_args()
    p = args.input
    if p.is_dir():
        p = next(iter(sorted(p.glob("*.vnfsprite"))), None)
    valid = p is not None and p.is_file() and p.suffix.lower() == ".vnfsprite"
    if valid:
        with p.open("rb") as stream:
            head = stream.read(24)
        valid = len(head) == 24 and head[:8] == bytes.fromhex("89504e470d0a1a0a")
    if args.command == "probe":
        emit(type="result", matched=valid, score=95 if valid else 0, label="Bridge 示例")
        return 0
    if not valid or not args.out:
        return 1
    settings = json.loads(args.settings.read_text(encoding="utf-8")) if args.settings else {}
    args.out.mkdir(parents=True, exist_ok=True)
    emit(type="log", level="info", message="正在复制示例图像")
    size = [int.from_bytes(head[i:i+4], "big") for i in (16, 20)]
    shutil.copyfile(p, args.out / "sprite.png")
    sheet = {"character": settings.get("character", "示例角色"), "name": p.stem,
             "size": size, "layers": [{"name": "原图", "file": "sprite.png"}]}
    tmp = args.out / "manifest.tmp"
    tmp.write_text(json.dumps({"sheets": [sheet]}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(args.out / "manifest.json")
    emit(type="progress", current=1, total=1, message="示例图像已就绪")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _init(target, runtime):
    folder = Path(target).resolve()
    pid = folder.name
    if not PLUGIN_ID_RE.fullmatch(pid) or PureWindowsPath(pid).is_reserved():
        raise ValueError("目标目录名须为有效的插件 id（2 至 64 位小写字母、数字、连字符或下划线）")
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise ValueError(f"目标目录非空或不是目录：{folder}")
    folder.mkdir(parents=True, exist_ok=True)
    m = {"schema": 1, "id": pid, "name": pid, "version": "0.1.0", "min_api": API_VERSION_STR,
         "runtime": runtime, "author": "", "description": "读取扩展名为 .vnfsprite 的 PNG 图像",
         "homepage": "", "license": "GPL-3.0-or-later", "asset_modes": ["sprite", "cg"],
         "match": {"extensions": [".vnfsprite"]}, "settings": [
             {"key": "character", "label": "角色名", "type": "string", "default": "示例角色"}]}
    if runtime == "python":
        m["entry"] = "__init__.py"
        (folder / "__init__.py").write_text(_DECODER, encoding="utf-8")
    else:
        m.update(bridge_kind="decoder", entry={"command": ["py", "-3.13", "bridge.py"], "timeout": 120})
        (folder / "bridge.py").write_text(_BRIDGE, encoding="utf-8")
        (folder / "README.md").write_text(
            "# Bridge 示例\n\n开发机需安装 Python 3.13 和 Windows py 启动器。复制一张 PNG，"
            "将副本命名为 hero.vnfsprite。在插件目录执行：\n\n"
            "\x60\x60\x60powershell\npy -3.13 bridge.py probe --input hero.vnfsprite --mode sprite\n"
            "py -3.13 bridge.py extract --input hero.vnfsprite --mode sprite --out result\n\x60\x60\x60\n\n"
            "正式原生插件可将 entry.command 换成包内可分发的 CLI；协议见宿主 docs/PLUGIN_BRIDGE_SPEC.md。\n",
            encoding="utf-8")
    (folder / "plugin.json").write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已创建 {runtime} 插件：{folder}")


def _object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"JSON 字段重复：{key}")
        obj[key] = value
    return obj


def _validate(folder):
    manifest = folder / "plugin.json"
    raw = json.loads(manifest.read_text(encoding="utf-8"), object_pairs_hook=_object)
    if not isinstance(raw, dict) or type(raw.get("schema")) is not int or raw["schema"] != 1:
        raise ValueError("plugin.json 必须是含 schema: 1 的对象")
    for key in ("id", "name", "version", "min_api", "runtime"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            raise ValueError(f"plugin.json 缺少有效字符串：{key}")
    if not PLUGIN_ID_RE.fullmatch(raw["id"]) or PureWindowsPath(raw["id"]).is_reserved():
        raise ValueError("插件 id 无效或为系统保留名称")
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*(?:[-+][0-9A-Za-z.-]+)?", raw["version"]):
        raise ValueError("version 应为数字版本号，例如 0.1.0")
    if not re.fullmatch(r"[0-9]+\.[0-9]+", raw["min_api"]):
        raise ValueError("min_api 应为 主版本.次版本")
    ok, why = check_api_compatibility(raw["min_api"])
    if not ok:
        raise ValueError(why)
    if raw["runtime"] not in ("python", "bridge") or raw.get("bridge_kind", "decoder") not in ("decoder", "archive"):
        raise ValueError("runtime 或 bridge_kind 无效")
    for key in ("author", "license", "description", "homepage"):
        if key in raw and not isinstance(raw[key], str):
            raise ValueError(f"{key} 应为字符串")
    modes = raw.get("asset_modes", ["sprite", "cg"])
    if not isinstance(modes, list) or not modes or any(x not in ("sprite", "cg") for x in modes):
        raise ValueError("asset_modes 只接受 sprite、cg")
    match = raw.get("match", {})
    if not isinstance(match, dict):
        raise ValueError("match 应为对象")
    for key in ("extensions", "globs"):
        vals = match.get(key, raw.get(key, []))
        if not isinstance(vals, list) or any(not isinstance(x, str) or not x for x in vals):
            raise ValueError(f"match.{key} 应为字符串数组")
    entry = raw.get("entry", "__init__.py" if raw["runtime"] == "python" else None)
    timeout = raw.get("timeout", 240)
    if isinstance(entry, dict):
        timeout = entry.get("timeout", timeout)
        entry = entry.get("command", entry.get("file"))
    if type(timeout) is not int or not 10 <= timeout <= 3600:
        raise ValueError("timeout 应为 10 至 3600 之间的整数秒数")
    args = [entry] if isinstance(entry, str) else entry
    if not isinstance(args, list) or not args or any(not isinstance(x, str) or not x.strip() for x in args):
        raise ValueError("entry 必须指定有效入口")
    fields = raw.get("settings", [])
    if not isinstance(fields, list):
        raise ValueError("settings 应为数组")
    seen = set()
    for f in fields:
        if not isinstance(f, dict) or not isinstance(f.get("key"), str) or not f["key"].strip() or f["key"] in seen:
            raise ValueError("设置项必须含唯一且非空的 key")
        seen.add(f["key"])
        kind = {"boolean": "bool", "integer": "int", "directory": "dir"}.get(f.get("type"), f.get("type", "string"))
        expected = {"bool": bool, "int": int, "file": str, "dir": str, "string": str, "select": str}.get(kind)
        if not expected or ("default" in f and type(f["default"]) is not expected):
            raise ValueError(f"设置项 {f['key']} 类型或默认值无效")
        if kind == "int" and not -1000000 <= f.get("default", 0) <= 1000000:
            raise ValueError("整数默认值超出表单范围")
        if kind == "select":
            options = f.get("options")
            if (not isinstance(options, list) or not options or any(not isinstance(x, str) for x in options)
                    or f.get("default", options[0]) not in options):
                raise ValueError("select 需要有效选项，默认值必须在选项中")
        if any(k in f and not isinstance(f[k], str) for k in ("label", "description", "filter")):
            raise ValueError("设置项的 label、description、filter 应为字符串")
    m = parse_plugin_manifest(manifest)
    exe = (folder / m.entry[0]).resolve()
    if m.runtime == "python" or m.entry[0] not in ("py", "python"):
        if not exe.is_relative_to(folder) or not exe.is_file():
            raise ValueError("插件入口必须是插件目录中存在的文件")
    if m.runtime == "python":
        if len(m.entry) != 1 or exe.suffix.lower() != ".py":
            raise ValueError("Python 入口应为单个 .py 文件")
        rec = PluginRecord(m, folder)
        PluginManager()._instantiate_record(rec)
        if not (rec.decoders or rec.archives or rec.codecs or rec.exporters):
            raise ValueError("没有注册任何可用的扩展类")
    return m


def _verify(folder, out):
    m = _validate(folder)
    out.mkdir(parents=True, exist_ok=True)
    dst = out / f"{m.id}-v{m.version}.zip"
    with tempfile.NamedTemporaryFile(dir=out, delete=False, suffix=".tmp") as tmp:
        temp = Path(tmp.name)
    try:
        with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as z:
            for base, dirs, files in os.walk(folder):
                dirs[:] = sorted(d for d in dirs if d not in (".git", "__pycache__") and Path(base) / d != out)
                for name in [*dirs, *files]:
                    path = Path(base) / name
                    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                        raise ValueError(f"插件目录不能包含链接：{path}")
                for name in sorted(files):
                    if name == ".DS_Store" or name.endswith((".pyc", ".pyo")) or name == ".git":
                        continue
                    path = Path(base) / name
                    if path == temp or (path.parent == out and path.match(f"{m.id}-v*.zip")):
                        continue
                    z.write(path, path.relative_to(folder).as_posix())
        temp.replace(dst)
    finally:
        temp.unlink(missing_ok=True)
    digest = sha256_file(dst)
    size = dst.stat().st_size
    home = m.homepage.rstrip("/") or f"https://github.com/YOUR_ACCOUNT/{m.id}"
    print(f"{dst}\n包大小：{size} 字节\nSHA-256: {digest}")
    print("注册表清单（发布前核对作者、仓库和 Release 资产地址）：")
    print(json.dumps({"id": m.id, "name": m.name, "description": m.description,
        "author": m.author or "YOUR_ACCOUNT", "homepage": home, "license": m.license,
        "runtime": m.runtime, "trust_tier": "community", "tags": [], "versions": [{
            "version": m.version, "min_api": m.min_api, "download_url":
            f"{home}/releases/download/v{m.version}/{dst.name}", "sha256": digest,
            "size": size, "changelog": ""}]}, ensure_ascii=False, indent=2))


def _test(folder, target, mode):
    from .discovery import discover
    from .export import compose
    from .intake import run
    from .options import Preferences

    started = perf_counter()
    manifest = parse_plugin_manifest(folder / "plugin.json")
    os.environ["VNFORGE_EXTRA_PLUGINS"] = str(folder)
    rec = MANAGER.reload().get(manifest.id)
    if not rec or rec.folder != folder or not rec.enabled or not rec.compatible or rec.error:
        raise ValueError((rec and rec.error) or "目标插件未启用或与同名安装冲突")
    stop = Event()
    source = discover(target, stop, mode)
    print(f"识别方式：{source.kind}  插件：{source.plugin_id or '宿主'}")
    codec_input = bool(rec.codecs) and source.kind in ("image", "directory")
    if source.plugin_id != manifest.id and not codec_input:
        raise ValueError("指定插件没有命中输入，请检查 probe、匹配规则或输入文件")

    job = Preferences().job(source)
    sheets = run(job, stop, lambda level, msg: print(f"[{level}] {msg}"), lambda *_: None)
    if not sheets or not sheets[0].layers:
        raise ValueError("未生成可合成的画布或图层")
    if codec_input:
        from .media import sniff

        ctx = MANAGER.make_context(rec, game_root=job.root, selected_path=target)
        files = dict.fromkeys(layer.asset.source for sheet in sheets for layer in sheet.layers)
        if not any(sniff(ctx.read_head(p, 1024), p.suffix).startswith(f"EXTIMG:{manifest.id}:") for p in files):
            raise ValueError("生成的图层没有使用指定插件的图像格式")
    with compose(sheets[0], sheets[0].defaults(), stop) as im:
        im.load()
        print(f"首张合成：{im.width} × {im.height}")
    canvases = [v.sheet for s in sheets for v in s.variants] + [s for s in sheets if not s.variants]
    print(f"画布：{len(canvases)}  图层：{sum(len(s.layers) for s in canvases)}  耗时：{perf_counter()-started:.3f} 秒")


def _console():
    # The windowed bootloader has no CRT console streams, even when launched from a shell.
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return
    if sys.stdout is None or sys.stderr is None:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        kernel = ctypes.windll.kernel32
        kernel.GetStdHandle.restype = wintypes.HANDLE
        handles = [kernel.GetStdHandle(i) for i in (-11, -12)]
        invalid = (None, 0, ctypes.c_void_p(-1).value)
        if any(h in invalid for h in handles):
            kernel.AttachConsole(-1)
        for name, code, original in zip(("stdout", "stderr"), (-11, -12), handles):
            if getattr(sys, name) is not None:
                continue
            handle = kernel.GetStdHandle(code) if original in invalid else original
            if handle not in invalid:
                fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
                setattr(sys, name, open(fd, "w", encoding="utf-8", errors="replace", buffering=1))
            else:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
    for stream in (sys.stdout, sys.stderr):
        if not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="replace")


def run_mdk_cli(argv: list[str]) -> int:
    _console()
    parser = argparse.ArgumentParser(prog="VNForge", description="VNForge 插件开发工具")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--plugin-init", metavar="目录")
    group.add_argument("--plugin-verify", metavar="目录")
    group.add_argument("--plugin-test", nargs=2, metavar=("插件目录", "游戏路径"))
    parser.add_argument("--runtime", choices=("python", "bridge"), default="python")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--mode", choices=("sprite", "cg"), default="sprite")
    try:
        args = parser.parse_args(argv)
        if args.plugin_init:
            _init(args.plugin_init, args.runtime)
        elif args.plugin_verify:
            folder = Path(args.plugin_verify).resolve()
            _verify(folder, args.out.resolve() if args.out else folder.parent)
        else:
            folder, target = (Path(p).resolve() for p in args.plugin_test)
            _test(folder, target, args.mode)
    except SystemExit as exc:
        return int(exc.code or 0)
    except Exception as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1
    return 0

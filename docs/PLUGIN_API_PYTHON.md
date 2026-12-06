# Python 插件 API v1.0

Python 插件仅依赖宿主内置的 Pillow 与 `vnforge.api.v1`，目录内放置 `plugin.json` 与 Python 入口即可从开发目录直接加载联调

## 清单（`plugin.json`）与设置

| 字段 | 类型与约束 |
| --- | --- |
| `schema`、`id`、`name` | 固定 `schema: 1`。`id` 匹配 `^[a-z0-9][a-z0-9_-]{1,63}$` 且避开 Windows 设备保留名，同时决定安装与缓存目录名 |
| `version`、`min_api` | 插件版本（推荐三段数字）与最低宿主 API 版本（如 `"1.0"`） |
| `runtime`、`entry` | `"python"` 或 `"bridge"`。Python 默认 `"__init__.py"`，Bridge 可填字符串或 `{"command": ["bin/tool.exe"], "timeout": 240}` |
| `author`、`description`、`homepage`、`license` | 维护者、功能简述、项目主页与开源/分发协议标识 |
| `asset_modes` | `["sprite", "cg"]`，缺省同时启用双模式 |
| `match` | 可选过滤规则，含 `globs` 与 `extensions` 数组（满足其一即进入探测，两者皆空则直接探测） |
| `bridge_kind`、`timeout` | Bridge 子类为 `"decoder"`（默认）或 `"archive"`，超时范围 `10`–`3600` 秒（默认 `240` 秒，入口对象内 `timeout` 优先） |
| `settings` | 设置面板字段数组，支持 `string`、`bool`、`int`（`-1000000`–`1000000`）、`select`（`options`）、`file`（`filter`）、`dir`，通过 `ctx.get_setting(key, default)` 读取 |

完整清单示例（含全部 6 种设置控件）：

```json
{
  "schema": 1, "id": "sample-sprite", "name": "示例立绘", "version": "0.1.0",
  "runtime": "python", "entry": "__init__.py", "min_api": "1.0",
  "author": "Sample", "license": "MIT", "homepage": "", "description": "读取示例立绘",
  "asset_modes": ["sprite", "cg"], "match": {"globs": ["*.vnfsprite"]},
  "settings": [
    {"key": "character", "type": "string", "label": "角色名", "default": "示例角色"},
    {"key": "cache", "type": "bool", "label": "保留中间图", "default": false},
    {"key": "padding", "type": "int", "label": "边缘留白", "default": 2},
    {"key": "quality", "type": "select", "label": "品质", "options": ["标准", "精细"], "default": "标准"},
    {"key": "driver", "type": "file", "label": "本地文件", "filter": "配置 (*.json);;所有文件 (*)", "default": ""},
    {"key": "assets", "type": "dir", "label": "资源目录", "description": "选择只读资源目录", "default": ""}
  ]
}
```

## 扩展基类与签名

所有扩展类需标注 `@register_plugin`（签名略去 `self`），探测方法须轻量、幂等且无副作用

| 基类与方法签名 | 用途与返回值 |
| --- | --- |
| `DecoderPlugin.probe(ctx: PluginContext) -> ProbeResult \| None` | 识别文件或目录，命中返回 `ProbeResult(score, label="", containers=(), detail="")`，分数 `1`–`100` |
| `DecoderPlugin.build_sheets(ctx: PluginContext) -> Sequence[SheetSpec]` | 返回一个或多个非空画布描述 |
| `ArchivePlugin.probe_archive(ctx: PluginContext) -> ProbeResult \| None` | 拆包器探测，竞标规则同上 |
| `ArchivePlugin.extract_archive(ctx: PluginContext) -> Path \| Sequence[Path]` | 解包输出至 `ctx.unpacked_dir` 并返回目录或文件列表 |
| `ImageCodecPlugin.sniff_image(head: bytes, suffix: str) -> str \| None` | 依据文件头与小写后缀识别自定义单图，命中返回短标签，可选声明类属性 `extensions` |
| `ImageCodecPlugin.decode_image(stream: BinaryIO, ctx: PluginContext) -> Image.Image` | 解码并返回 Pillow 图像 |
| `ExporterPlugin.export_single(req: SingleExportRequest, ctx: PluginContext) -> Path` | 写单张输出文件至 `req.destination` 并返回实际路径（`format_label`、`file_extension` 声明格式） |
| `ExporterPlugin.export_batch(req: BatchExportRequest, ctx: PluginContext) -> Path` | `supports_batch=True` 时处理 `req.items` 队列并返回输出目录 |

## 画布、变体与惰性图像源

`ImageSource` 提供 `size`、`label_path`、`open_image()` 与 `open_thumb()`，应返回按需可重复打开的 RGBA 图像（避免持有待关闭的文件句柄）

| 图像源类型 | 适用场景 |
| --- | --- |
| `FileImageSource(path, size=(0, 0), thumb_path=None)` | 磁盘图像文件 |
| `ArchiveSliceSource(archive, offset, length, size, virtual_name="", decoder=None, stamp=0)` | 按需从大型封包切片区间解码 |
| `CroppedImageSource(base, crop_box, virtual_name="", alpha_mask_source=None, alpha_mask_box=None)` | 裁剪子矩形或替换 Alpha 通道 |
| `CachedImageSource(cache_png, size, render_fn)` | 首次渲染落地无损 PNG 后复用缓存（命名应体现关键渲染参数） |
| `MemoryImageSource(name, size, render_fn)` | 按需内存生成 RGBA 图像 |

核心数据结构说明：
- `LayerSpec(name, source, group=("原图",), *, x=0, y=0, opacity=255, visible=True, replace=False, rank=None, match="插件", focus_box=None)`：`x, y` 为画布左上角偏移。`replace=True` 且 `opacity=255` 时按矩形直接覆盖像素（可还原消失区域），其余使用 Alpha 合成。`focus_box=(left, top, right, bottom)` 仅作缩略图局部取景框
- `SheetSpec(character, name, size, layers=(), *, source=None, variants=())` 与 `VariantSpec(outfit, sheet, *, scale="标准")`：同一姿态存在多套服装或尺寸变体时，用 `variants` 挂载对应子画布，工作台自动生成「服装 / 尺寸」联动标签

## PluginContext 成员

| 属性 / 方法 | 含义 |
| --- | --- |
| `plugin_id`、`plugin_dir` | 插件 ID 与安装或开发目录路径 |
| `game_root`、`selected_path`、`containers` | 游戏根目录、当前目标与探测返回的容器元组（导出时 `selected_path` 为输出目标） |
| `asset_mode`、`workers`、`timeout` | `"sprite"` 或 `"cg"`、建议并发数、本次调用超时秒数 |
| `work_dir`、`cache_dir`、`unpacked_dir`、`shared_cache_dir` | 分层隔离的工作、缓存与解包目录 |
| `check_cancel() -> None` | 检测取消标记，长循环中定期调用并在取消时抛出 `CancelledError` |
| `log(level, message)`、`progress(current, total, message)` | 输出日志（`info` / `warn` / `error` / `success`）与进度（未知总数传 `0`） |
| `get_setting(key, default=None)` | 读取当前插件设置值 |
| `read_head(path, size=64) -> bytes` | 安全读取文件头字节 |
| `iter_files(globs=None, *, max_depth=4)` | 遍历游戏目录文件，自动跳过存档、缓存与链接目录 |
| `run_bridge(executable, args, *, cwd=None, env=None, timeout=None)` | 运行独立 CLI 进程并托管日志、进度、取消与超时清理 |
| `load_bridge_manifest(manifest_path)` | 读取校验 `manifest.json` 为 `SheetSpec` 列表 |

## SDK 辅助工具（`vnforge.api.v1.utils`）

- `decode_text(data, *, prefix=False)`：自动探测编码并解码 KiriKiri / 常见日中文文本
- `decode_tlg(source)`：解码 TLG0 / 5 / 6 图像
- `compose_sheet(sheet, selected_indices=None, *, trim=False)`：按宿主完全一致的规则合成 RGBA 图像
- `bake_diff_layers(character, pose_name, base_name, base_image, expression_frames, *, base_group=("底图",), diff_group=("表情",), padding=2)`：对比同尺寸静帧四通道像素差异，自动裁切最小包围矩形并输出「身体底图 + 局部表情替换块」
- `pe_architecture(path)` / `sha256_file(path)` / `atomic_write_bytes(path, data)`：PE 位数检测、流式 SHA-256 与同目录原子写文件

## 最小可运行示例（解码器 + 导出器）

将下列代码保存为清单同目录下的 `__init__.py`（测试输入使用 `.vnfsprite` 后缀的 PNG 副本）：

```python
from vnforge.api.v1 import (
    DecoderPlugin, ExporterPlugin, FileImageSource, LayerSpec, ProbeResult, SheetSpec, register_plugin,
)

@register_plugin
class SampleDecoder(DecoderPlugin):
    def probe(self, ctx):
        p = ctx.selected_path
        p = next(iter(sorted(p.glob("*.vnfsprite"))), None) if p.is_dir() else p
        if p and p.suffix.lower() == ".vnfsprite" and ctx.read_head(p, 8) == bytes.fromhex("89504e470d0a1a0a"):
            return ProbeResult(95, "示例立绘", (p,))

    def build_sheets(self, ctx):
        ctx.check_cancel()
        image = FileImageSource(ctx.containers[0])
        return [SheetSpec(ctx.get_setting("character", "示例角色"), image.path.stem,
                          image.size, [LayerSpec("底图", image)], source=image.path)]

@register_plugin
class TiffExporter(ExporterPlugin):
    format_label = "TIFF"
    file_extension = "tif"
    supports_batch = True

    def export_single(self, req, ctx):
        ctx.check_cancel()
        with req.compose() as image:
            image.save(req.destination, format="TIFF")
        return req.destination

    def export_batch(self, req, ctx):
        for i, item in enumerate(req.items, 1):
            self.export_single(item, ctx)
            ctx.progress(i, len(req.items), "正在导出 TIFF")
        return req.output_dir
```

## MDK 本地调试命令

```powershell
py -3.13 VNForge.py --plugin-init "$env:TEMP/sample-sprite"
py -3.13 -c "from PIL import Image; import tempfile; from pathlib import Path; Image.new('RGBA',(32,48),(40,90,180,192)).save(Path(tempfile.gettempdir())/'hero.vnfsprite','PNG')"
py -3.13 VNForge.py --plugin-test "$env:TEMP/sample-sprite" "$env:TEMP/hero.vnfsprite" --mode sprite
py -3.13 -m vnforge --plugin-verify "$env:TEMP/sample-sprite" --out "$env:TEMP/vnf-packages"
```

- `--plugin-init` 支持 `--runtime bridge`，且不覆盖非空目录
- `--plugin-test` 执行完整识别、导入与首张合成校验，失败返回非零退出码
- `--plugin-verify` 校验并生成标准 ZIP、真实字节数、SHA-256 与初始注册表 JSON 记录

# Python 插件 API v1.0

下面的例子只依赖宿主已带的 Pillow 和 `vnforge.api.v1`。在安装前可以直接从开发目录试运行。一个目录包含 `plugin.json` 和一个可导入的 Python 入口；多个扩展类可共用这份清单。

## 清单和设置

| 字段 | 类型与约束 |
| --- | --- |
| `schema`、`id`、`name` | 规范清单显式写 `1`、唯一 ID、显示名称。ID 匹配 `^[a-z0-9][a-z0-9_-]{1,63}$`，避开 Windows 设备保留名；它决定安装及缓存目录 |
| `version`、`min_api` | 插件发布版本（推荐三段数字）与最低宿主 API（如 `"1.0"`）；两个版本各自独立 |
| `runtime`、`entry` | `python` 或 `bridge`。Python 入口默认为 `"__init__.py"`；Bridge 填包内命令行程序或字符串数组。对象形式可用 `{"command":["bin/tool.exe"],"timeout":120}`，`file` 可指定单个入口 |
| `author`、`description`、`homepage`、`license` | 字符串：维护者、用途、项目主页、许可证标识。开发时可为空；公开发布应补全 |
| `asset_modes` | `["sprite","cg"]`，缺省同时支持立绘和 CG；也可只列一种 |
| `match` | 可选对象；`globs` 是模式数组，`extensions` 是扩展名数组。两类条件满足其一即可。文件匹配名称或后缀；目录的后缀检查只看直接子文件，glob 由目录展开。两者都不填则交由 probe 检查 |
| `bridge_kind`、`timeout` | Bridge 专用类别 `decoder`（默认）或 `archive`；超时单位秒，清单默认为 240，取值 10–3600。入口对象内的超时优先 |
| `settings` | 可选的设置对象数组；按声明顺序显示。每项以唯一 `key` 读写，可指定 `label`、`type`、`default`、`description`。`options` 用于 select，`filter` 用于 file |

加载器也能识别一些旧写法，如 `api_version`、`upstream`、顶层 `globs` / `extensions`。新包请使用表中的名称。下面是一份可直接用于后文解码器的完整清单，也示范了全部六种控件：

```json
{
  "schema": 1, "id": "sample-sprite", "name": "示例立绘", "version": "0.1.0",
  "runtime": "python", "entry": "__init__.py", "min_api": "1.0",
  "author": "Sample", "license": "MIT", "homepage": "", "description": "读取示例立绘",
  "asset_modes": ["sprite", "cg"], "match": {"globs": ["*.vnfsprite"]},
  "settings": [
    {"key":"character","type":"string","label":"角色名","default":"示例角色"},
    {"key":"cache","type":"bool","label":"保留中间图","default":false},
    {"key":"padding","type":"int","label":"边缘留白","default":2},
    {"key":"quality","type":"select","label":"品质","options":["标准","精细"],"default":"标准"},
    {"key":"driver","type":"file","label":"本地文件","filter":"配置 (*.json);;所有文件 (*)","default":""},
    {"key":"assets","type":"dir","label":"资源目录","description":"选择只读资源的位置","default":""}
  ]
}
```

字符串对应单行输入框，布尔值对应复选框，整数对应步进框（−1000000 至 1000000），枚举对应下拉框，文件与目录各提供浏览按钮。设置保存在便携程序同目录的 `data/settings.ini`，调用 `ctx.get_setting("character", "示例角色")` 读取当前值。

## 扩展入口

每个实现类都使用 `@register_plugin`。基类提供 `id`、`name`、`version`；未指定的 ID 和名称由清单补充，版本来自清单。下列签名省略 `self`。探测应轻量、可重复且无副作用。

| 基类与签名 | 用途及返回值 |
| --- | --- |
| `DecoderPlugin.probe(ctx: PluginContext) -> ProbeResult \| None` | 识别目录或文件；`ProbeResult(score, label="", containers=(), detail="")`，分数 1–100，未命中返回 `None` |
| `DecoderPlugin.build_sheets(ctx: PluginContext) -> Sequence[SheetSpec]` | 返回一个或多个非空画布；可用 `asset_modes` 限制识别模式 |
| `ArchivePlugin.probe_archive(ctx: PluginContext) -> ProbeResult \| None` | 拆包器参与同一轮竞标，规则同上，也支持 `asset_modes` |
| `ArchivePlugin.extract_archive(ctx: PluginContext) -> Path \| Sequence[Path]` | 解包到 `ctx.unpacked_dir` 下，返回要扫描的目录；也可返回该目录下要处理的文件列表 |
| `ImageCodecPlugin.sniff_image(head: bytes, suffix: str) -> str \| None` | 用头部字节与小写后缀识别自定义单图，命中返回短标签。可声明 `extensions = (".myimg",)`，空元组不限后缀 |
| `ImageCodecPlugin.decode_image(stream: BinaryIO, ctx: PluginContext) -> Image.Image` | 从已打开的二进制输入流读取，返回 Pillow 图像；宿主转换为 RGBA 并生成缓存 |
| `ExporterPlugin.export_single(req: SingleExportRequest, ctx: PluginContext) -> Path` | 按 `req.destination` 写文件，返回实际路径。格式由 `format_label`、`file_extension` 声明 |
| `ExporterPlugin.export_batch(req: BatchExportRequest, ctx: PluginContext) -> Path` | `supports_batch=True` 时实现；处理 `req.items`，返回实际输出目录 |

v1.0 的执行器按清单 ID 分派，构建画布、拆包或解码单图时各取该类的第一个实例。一个包可以同时实现不同类别；同类的多种格式应在同一实现内分派。单图扩展只接管内置格式与文本识别均未命中的输入。

## 画布、变体与惰性图像

`ImageSource` 描述 `size=(宽,高)`、用于显示与识别缩略图的 `label_path`、`open_image()` 和 `open_thumb()`。使用可重复打开的 RGBA 来源；不要把马上就会被关闭的文件句柄留给延迟回调。不同图层的虚拟名称应可区分。

| 来源 | 构造与适用场景 |
| --- | --- |
| `FileImageSource(path, size=(0,0), thumb_path=None)` | 磁盘图像；省略尺寸时从文件头读取，可单独指定缩略图 |
| `ArchiveSliceSource(archive, offset, length, size, virtual_name="", decoder=None, stamp=0)` | 按需读取封包字节区间；解码函数可返回 Pillow 图像或编码图像字节。按区间缓存，并检查封包修改时间 |
| `CroppedImageSource(base, crop_box, virtual_name="", alpha_mask_source=None, alpha_mask_box=None)` | 在已有来源上取子矩形，可用另一图像的 alpha 替换透明度 |
| `CachedImageSource(cache_png, size, render_fn)` | 第一次调用时渲染并保存无损 PNG，后续优先读缓存；文件名应体现渲染参数与版本 |
| `MemoryImageSource(name, size, render_fn)` | 按需在内存中生成、转换为 RGBA；回调可能被调用多次 |

`LayerSpec(name, source, group=("原图",), *, x=0, y=0, opacity=255, visible=True, replace=False, rank=None, match="插件", focus_box=None)`。`x,y` 为图层左上角在画布内的位置。按从底到顶的顺序交付图层；`rank` 是排序信息，`group` 为分组路径。默认组合通常在每组选择第一个可见层。`opacity` 为 0–255；`replace=True` 且不透明度为 255 时，按矩形直接替换 RGBA，能恢复透明或半透明像素；普通叠加使用 alpha 合成。`focus_box=(left,top,right,bottom)` 为图层局部坐标，供表情预览取景，不影响导出。

`SheetSpec(character, name, size, layers=(), *, source=None, variants=())` 定义角色、姿态、画布尺寸与图层；`source` 给出可辨识的来源路径。`VariantSpec(outfit, sheet, *, scale="标准")` 把一套服装与一个尺寸绑定到一张独立子画布。例如 `variants=[VariantSpec("制服", near, scale="近景"), VariantSpec("制服", far, scale="远景"), VariantSpec("私服", casual, scale="近景")]`。同一姿态下只提供真实存在的组合；用户选服装或尺寸后，工作台切换到对应子画布。父图层为空时使用首个变体作为初始画布。

## PluginContext

| 属性 / 方法 | 含义 |
| --- | --- |
| `plugin_id`、`plugin_dir` | 当前插件的清单 ID、安装或开发目录 |
| `game_root`、`selected_path`、`containers` | 游戏根目录、当前目标、探测返回的容器路径元组。导出时 `selected_path` 为用户选择的输出路径 |
| `asset_mode`、`workers`、`timeout` | 资源类型 `sprite/cg`、宿主建议的工作进程数和本次调用的超时秒数 |
| `work_dir`、`cache_dir`、`unpacked_dir` | 当前游戏和插件专用的工作、缓存与解包目录，访问时创建 |
| `shared_cache_dir` | 同一插件跨游戏共享的缓存，勿写游戏私有状态 |
| `check_cancel() -> None` | 已取消时抛出 `CancelledError`；长循环在每批工作之间调用 |
| `log(level, message)`、`progress(current, total, message)` | 日志等级为 `info/warn/error/success`；未知总数用 0 |
| `get_setting(key, default=None)` | 从该插件的设置快照取值 |
| `read_head(path, size=64) -> bytes` | 读文件头，I/O 错误时返回空字节 |
| `iter_files(globs=None, *, max_depth=4)` | 枚举游戏根目录文件，可用名称或相对路径模式过滤；跳过存档、缓存和目录链接 |
| `run_bridge(executable, args, *, cwd=None, env=None, timeout=None) -> BridgeResult` | 启动独立 CLI，处理日志、进度、取消与超时。结果含 `returncode`、有上限的 `stdout_lines`、最后的结果字典 `payload`；非零退出引发异常 |
| `load_bridge_manifest(manifest_path) -> list[SheetSpec]` | 读取 Bridge 产物清单，拒绝越过清单目录的图像路径 |

## SDK 工具

从 `vnforge.api.v1.utils` 导入：

- `decode_text(data, *, prefix=False)` 尝试识别 UTF、日文及中文编码和支持的 KiriKiri 文本；`prefix=True` 用于仅有头部数据的探测。
- `decode_tlg(source)` 从字节或二进制流解码 TLG0/5/6；`compose_sheet(sheet, selected_indices=None, *, trim=False)` 按宿主规则合成 RGBA，省略索引使用默认图层。
- `bake_diff_layers(character, pose_name, base_name, base_image, expression_frames, *, base_group=("底图",), diff_group=("表情",), padding=2)` 接收同尺寸的静态渲染帧。例如 `bake_diff_layers("葵", "正面", "平静", neutral, {"笑":smile, "闭眼":blink}, padding=0)`。逐像素比较四个通道，取每个表情改变区域的最小外接矩形，按 padding 向外扩张并裁到画布边界。所得画布含一张完整身体、一块默认表情和可切换的替换块。它只处理已渲染好的图像，不负责加载骨骼模型；相机、姿态和画布必须对齐，全身移动会产生大差分。
- `pe_architecture(path)` 读取 PE 头，识别 x86/x64，未知返回 `None`；`sha256_file(path)` 分块计算十六进制 SHA-256；`atomic_write_bytes(path, data)` 用同目录临时文件替换目标。

## 可运行的解码器与导出器

将下例保存为上文清单旁的 `__init__.py`。输入是扩展名改为 `.vnfsprite` 的 **PNG 副本**。

```python
from vnforge.api.v1 import (
    DecoderPlugin, FileImageSource, LayerSpec, ProbeResult, SheetSpec, register_plugin,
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
```

下面是完整的导出扩展，可直接追加到同一 `__init__.py`。它将用户选中的画面写为无损 TIFF，既支持单张也支持队列。

```python
from vnforge.api.v1 import ExporterPlugin, register_plugin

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

`SingleExportRequest` 提供 `destination`、`character`、`pose_name`、`canvas_size`、`selected_indices`、`trim`；`compose(trim=None)` 使用用户的裁切选择，传 `trim=False` 可保留完整画布。分层导出可读 `active_layers`：每项是 `(名称, 分组, x, y, 不透明度, 是否替换, RGBA图像)`。`BatchExportRequest` 提供 `output_dir`、`items`、`trim`，每项均有独立的路径与图层快照。

## Windows MDK 调试

在 VNForge 源码目录的 PowerShell 中运行。这里创建一张测试图，不依赖真实游戏。

```powershell
py -3.13 VNForge.py --plugin-init "$env:TEMP/sample-sprite"
py -3.13 -c "from PIL import Image; import tempfile; from pathlib import Path; Image.new('RGBA',(32,48),(40,90,180,192)).save(Path(tempfile.gettempdir())/'hero.vnfsprite','PNG')"
py -3.13 VNForge.py --plugin-test "$env:TEMP/sample-sprite" "$env:TEMP/hero.vnfsprite" --mode sprite
py -3.13 -m vnforge --plugin-verify "$env:TEMP/sample-sprite" --out "$env:TEMP/vnf-packages"
```

`--plugin-init` 也支持 `--runtime bridge`，且不会覆盖非空目录。`--plugin-test` 走实际识别、导入和首张合成，输出命中方式、画布数、图层数、耗时；未命中目标插件或运行失败返回非零。导出器单独在桌面工作台用“扩展”测试。`--plugin-verify` 会实际导入 Python 入口，排除 Git 文件和字节码，输出 ZIP、字节数、SHA-256 和注册表 JSON；缺省输出到插件的上一级目录。公开发布前补全作者和真实 Release 地址。便携版可将 `py -3.13 VNForge.py` 换成 `.\VNForge.exe`。普通 `.\VNForge.exe "D:\gal\游戏"` 继续启动图形工作台。

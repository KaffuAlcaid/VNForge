# Bridge CLI 协议 v1

Bridge 是独立外部进程，可用 C#、C++、Rust 或任意可执行脚本实现。64 位 VNForge 可通过 Bridge 拉起 32 位 CLI 对接匹配位数的驱动模块。进程异常仅导致单次导入失败，不崩溃主界面

## 命令行调用约定

在 `plugin.json` 中声明 `"runtime": "bridge"`、`"bridge_kind": "decoder"` 与 `"entry": {"command": ["bin/renderer.exe"], "timeout": 240}`。工作目录固定为插件根目录，宿主不经由 shell 直接追加下列子命令执行：

```text
renderer.exe probe --input <目标路径> --mode <sprite|cg>
renderer.exe extract --input <目标路径> --mode <sprite|cg> --out <输出目录> --settings <UTF-8 JSON路径>
```

- **probe**：预算上限 15 秒。未命中正常退出（返回 0）并输出 `{"type":"result","matched":false,"score":0}`，命中输出 `{"type":"result","matched":true,"score":95,"label":"显示标签"}`（仅确证命中才报 85 分以上）
- **decoder 的 extract**：宿主预设好输出目录并将当前设置写入 `--settings` JSON。将产物图像写入 `--out`，最后**原子写入** `manifest.json`，成功返回 0，异常非零返回且不残留半成品清单
- **archive 的 extract**：声明 `"bridge_kind": "archive"` 时宿主仅传 `--input`、`--mode` 与 `--out`（共用 CLI 应将 `--settings` 设为可选参数）。解出散件图像与坐标表至 `--out`，无需生成 `manifest.json`

## 标准输出流协议（JSON Lines）

每行输出一个完整 UTF-8 JSON 对象并立即刷新 `stdout`（`stderr` 自动合并至 `stdout`），支持以下事件类型：

```jsonl
{"type":"log","level":"info","message":"找到两个服装变体"}
{"type":"progress","current":1,"total":2,"message":"正在渲染制服"}
{"type":"progress","current":2,"total":2,"message":"已写入画布"}
{"type":"result","sheets":1}
```

- `level` 支持 `"info"`、`"warn"`、`"error"`、`"success"`
- `progress` 中 `total: 0` 表示未知总步数
- 取消或超时时宿主的终止操作会直接结束整棵子进程树

## `manifest.json` 结构规范（Schema v1）

所有图层路径须位于 `--out` 目录内（相对路径），单边像素范围 `1`–`30000`，单层面积不超过 `48,000,000` 像素。省略图层 `size` 时宿主从文件头读取，省略 `name` 取文件名，省略 `rank` 取数组下标

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "type": "object",
  "required": ["sheets"],
  "properties": {
    "schema": {"const": 1},
    "sheets": {"type": "array", "minItems": 1, "items": {"$ref": "#/$defs/sheet"}}
  },
  "$defs": {
    "size": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "integer", "minimum": 1, "maximum": 30000}},
    "box": {"type": "array", "minItems": 4, "maxItems": 4, "items": {"type": "integer"}},
    "layer": {
      "type": "object", "required": ["file"],
      "properties": {
        "file": {"type": "string", "minLength": 1},
        "name": {"type": "string"},
        "group": {"oneOf": [{"type": "string"}, {"type": "array", "minItems": 1, "items": {"type": "string"}}], "default": ["原图"]},
        "size": {"$ref": "#/$defs/size"},
        "x": {"type": "integer", "default": 0}, "y": {"type": "integer", "default": 0},
        "opacity": {"type": "integer", "minimum": 0, "maximum": 255, "default": 255},
        "visible": {"type": "boolean", "default": true},
        "replace": {"type": "boolean", "default": false},
        "rank": {"type": "integer"},
        "match": {"type": "string", "default": "精确"},
        "focus_box": {"$ref": "#/$defs/box"}
      }
    },
    "variant": {
      "type": "object", "required": ["sheet"],
      "properties": {
        "outfit": {"type": "string", "default": "默认"},
        "scale": {"type": "string", "default": "标准"},
        "sheet": {"$ref": "#/$defs/sheet"}
      }
    },
    "sheet": {
      "type": "object", "required": ["size"],
      "properties": {
        "character": {"type": "string", "default": "角色"},
        "name": {"type": "string", "default": "姿态"},
        "size": {"$ref": "#/$defs/size"},
        "layers": {"type": "array", "items": {"$ref": "#/$defs/layer"}},
        "variants": {"type": "array", "items": {"$ref": "#/$defs/variant"}}
      },
      "anyOf": [
        {"required": ["layers"], "properties": {"layers": {"minItems": 1}}},
        {"required": ["variants"], "properties": {"variants": {"minItems": 1}}}
      ]
    }
  }
}
```

多变体输出示例（含服装与尺寸联动切换）：

```json
{
  "schema": 1,
  "sheets": [{
    "character": "葵", "name": "正面", "size": [32, 48],
    "variants": [
      {"outfit": "制服", "scale": "标准", "sheet": {"character": "葵", "name": "制服标准", "size": [32, 48], "layers": [{"file": "sprite.png", "group": ["底图"]}]}},
      {"outfit": "制服", "scale": "近景", "sheet": {"character": "葵", "name": "制服近景", "size": [32, 48], "layers": [{"file": "sprite.png", "group": ["底图"]}]}},
      {"outfit": "私服", "scale": "标准", "sheet": {"character": "葵", "name": "私服标准", "size": [32, 48], "layers": [{"file": "sprite.png", "group": ["底图"]}]}}
    ]
  }]
}
```

## 缓存命中规则

- 宿主对排序后的设置快照与输入元数据取 SHA-256 前 24 位作为指纹。单文件记录文件名、大小与纳秒修改时间，目录最多抽样 250 个文件（单层最多进入 16 个非隐藏子目录）
- 解码缓存：`ctx.cache_dir/<mode>_<指纹>/manifest.json`
- 拆包缓存：`ctx.unpacked_dir/<mode>_<指纹>/.vnforge_done`
- 调测更新 CLI 算法后请清理对应插件缓存目录再复测

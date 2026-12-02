# Bridge CLI 协议 v1

Bridge 是独立进程。C#、C++、Rust 或脚本都能实现，只需能接收参数、读写文件和输出 UTF-8 JSON 行。64 位 VNForge 可启动 32 位 CLI，由后者加载与其位数匹配的游戏驱动 DLL。进程异常可以转为一次任务失败；独立发布也便于逐项说明组件许可证。Bridge 仍拥有当前用户权限，不是权限沙盒。

## 入口与参数

在 `plugin.json` 声明 `"runtime":"bridge"`、`"bridge_kind":"decoder"` 和 `"entry":{"command":["bin/renderer.exe"],"timeout":240}`。首项为程序，其余为固定前缀参数，宿主追加下列子命令。工作目录默认是插件目录，不通过 shell 拼接。MDK 示例用 `["py","-3.13","bridge.py"]`，只需开发机安装 Python；原生 CLI 不需要这个解释器。

```text
renderer.exe probe --input <用户所选文件或目录> --mode sprite
renderer.exe extract --input <同一目标> --mode sprite --out <宿主提供的目录> --settings <UTF-8 JSON 文件>
```

`--mode` 为 `sprite` 或 `cg`。`probe` 只读取足以识别格式的特征，成功执行返回 0；不匹配也应正常退出，输出 `{"type":"result","matched":false,"score":0}`。命中时最后输出例如：

```json
{"type":"result","matched":true,"score":95,"label":"示例立绘"}
```

`score` 为 1–100；给出确证时才报 85 分以上。探测的超时至多 15 秒。v1 包装器接受未带 `type` 的结果对象，但新实现请显式标记。`extract` 成功退出码为 0，非零为失败，宿主会显示末尾诊断；不要在异常时发布半写入的 `manifest.json`。

- **decoder**：宿主创建输出目录；`--settings` 是路径，文件内容为 `key → 当前值` 的 JSON 对象。将图像写入 `--out`，最后原子替换该目录内的 `manifest.json`。输出路径可含空格与中文。
- **archive**：声明 `"bridge_kind":"archive"`。v1.0 拆包包装器传 `--input`、`--mode`、`--out`，不传 `--settings`；共用解析器时将此参数设为可选。把可识别的散件和坐标文件写入输出目录，由宿主扫描，无需画布清单。

## 输出流

每条消息单独一行，每行一个完整 JSON 对象；写出后及时刷新 stdout，不对整段日志做一次性 JSON 编码。stderr 会合并至 stdout，普通文本只作为诊断。子进程持续工作时也要正确响应宿主终止。

```jsonl
{"type":"log","level":"info","message":"找到两个服装变体"}
{"type":"progress","current":1,"total":2,"message":"正在渲染制服"}
{"type":"progress","current":2,"total":2,"message":"已写入画布"}
{"type":"result","sheets":1}
```

`level` 支持 `info`、`warn`、`error`、`success`。`total:0` 表示未知。结果对象只用于探测或诊断；解码器的正式产物从磁盘清单读取。宿主保留有限的末尾输出，会在取消或超时后终止仍运行的进程树。

## manifest.json 的 JSON Schema

以下为作者侧验证规范（JSON Schema 2020-12）。宿主按字段读取，不要求安装 JSON Schema 库。每个图层文件必须位于清单目录内（可在子目录），路径使用相对路径。尺寸为像素，单边最多 30000，面积不超过 4800 万像素；面积和实际路径边界需在 Schema 以外检查。分组、替换与取景框的几何含义同 [Python API](PLUGIN_API_PYTHON.md)。

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "type": "object",
  "required": ["sheets"],
  "properties": {
    "schema": {"const": 1},
    "sheets": {"type":"array","minItems":1,"items":{"$ref":"#/$defs/sheet"}}
  },
  "$defs": {
    "size": {"type":"array","minItems":2,"maxItems":2,"items":{"type":"integer","minimum":1,"maximum":30000}},
    "box": {"type":"array","minItems":4,"maxItems":4,"items":{"type":"integer"}},
    "layer": {
      "type":"object","required":["file"],
      "properties": {
        "file":{"type":"string","minLength":1},
        "name":{"type":"string"},
        "group":{"oneOf":[{"type":"string"},{"type":"array","minItems":1,"items":{"type":"string"}}],"default":["原图"]},
        "size":{"$ref":"#/$defs/size"},
        "x":{"type":"integer","default":0},"y":{"type":"integer","default":0},
        "opacity":{"type":"integer","minimum":0,"maximum":255,"default":255},
        "visible":{"type":"boolean","default":true},
        "replace":{"type":"boolean","default":false},
        "rank":{"type":"integer"},
        "match":{"type":"string","default":"精确"},
        "focus_box":{"$ref":"#/$defs/box"}
      }
    },
    "variant": {
      "type":"object","required":["sheet"],
      "properties":{"outfit":{"type":"string","default":"默认"},"scale":{"type":"string","default":"标准"},
                    "sheet":{"$ref":"#/$defs/sheet"}}
    },
    "sheet": {
      "type":"object","required":["size"],
      "properties":{
        "character":{"type":"string","default":"角色"},"name":{"type":"string","default":"姿态"},
        "size":{"$ref":"#/$defs/size"},
        "layers":{"type":"array","items":{"$ref":"#/$defs/layer"}},
        "variants":{"type":"array","items":{"$ref":"#/$defs/variant"}}
      },
      "anyOf":[{"required":["layers"],"properties":{"layers":{"minItems":1}}},
               {"required":["variants"],"properties":{"variants":{"minItems":1}}}]
    }
  }
}
```

不提供图层 `size` 时宿主读取实际图像尺寸；未填 `name` 用文件名，未填 `rank` 用图层在数组内的位置。下面的清单可配合 MDK Bridge 生成的 `sprite.png` 使用。为方便直接试读，三个变体共用同一张图；实际渲染器应为每种组合写出对应尺寸的独立资产，并填写真实画布尺寸。

```json
{
  "schema":1,"sheets":[{
    "character":"葵","name":"正面","size":[32,48],
    "variants":[
      {"outfit":"制服","scale":"标准","sheet":{"character":"葵","name":"制服标准","size":[32,48],"layers":[{"file":"sprite.png","group":["底图"]}]}},
      {"outfit":"制服","scale":"近景","sheet":{"character":"葵","name":"制服近景","size":[32,48],"layers":[{"file":"sprite.png","group":["底图"]}]}},
      {"outfit":"私服","scale":"标准","sheet":{"character":"葵","name":"私服标准","size":[32,48],"layers":[{"file":"sprite.png","group":["底图"]}]}}
    ]
  }]
}
```

## 缓存与复测

包装器对按键排序的设置 JSON 和输入元数据取 SHA-256，截取前 24 个十六进制字符。单文件输入纳入文件名、长度和纳秒修改时间；目录按排序抽样，最多 250 个文件，每层最多进入 16 个非隐藏子目录。解码缓存为 `ctx.cache_dir/<mode>_<指纹>/manifest.json`，存在即读取；拆包缓存为 `ctx.unpacked_dir/<mode>_<指纹>/.vnforge_done`，命中直接返回目录。设置或输入元数据变化通常触发重建。该指纹不校验所有文件内容，也不包含插件版本；更改渲染算法后，开发者应清除本插件对应的旧缓存再比较结果。

可用 `py -3.13 VNForge.py --plugin-init <目录> --runtime bridge` 生成无需编译的完整示例；复制一张 PNG，改名 `hero.vnfsprite`，再执行 `--plugin-test <插件目录> <图片路径> --mode cg`。第一次应执行子进程提取，第二次应报告命中渲染缓存。

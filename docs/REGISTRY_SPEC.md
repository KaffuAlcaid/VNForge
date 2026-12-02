# 去中心化插件市场注册表 v1

市场源是一个 UTF-8 JSON 索引。作者维护代码和安装包，注册表维护索引与信任标记，宿主在用户主动操作时读取索引或下载所选版本。整个工作台可以只用本地 ZIP，不依赖公共注册表上线。切换源不会卸载已有插件。

## 从发布插件到被搜索到

1. 在源码仓维护插件和许可证。执行 `py -3.13 VNForge.py --plugin-verify <插件目录> --out <产物目录>`，保存 ZIP、实际字节数和 SHA-256。
2. 为该版本建立 GitHub Release（或等价的 HTTPS 静态托管），上传生成的原始 ZIP。校验对象是发布资产本身，不要改用托管平台自动生成的源码包，也不要复用同版本地址替换包。
3. 向 `VNForge-registry` 提交 `manifests/<id>.json` 的 PR。直接使用 MDK 最后一段 JSON，填入真实作者、主页、Release 下载地址和变更说明；新投稿使用 `community`。更新版本时保留历史版本。
4. 注册表 CI 的发布契约是验证字段、文件名与 ID 唯一性、版本、下载地址、大小、SHA-256、包内清单及 API 声明；审核后将有效记录聚合至 `dist/index.json`。等级由源维护者审核。这里描述注册表仓的职责；VNForge 客户端不会代替维护者上传 ZIP、提交 PR 或运行远端 CI。
5. 用户在“插件中心 → 插件市场”填写索引地址并点“刷新市场”。搜索名称、ID、作者、标签或简介后即可安装。默认源是 `https://raw.githubusercontent.com/KaffuAlcaid/VNForge-registry/main/dist/index.json`；自托管源只需提供相同结构。

## 作者清单与聚合索引

单份 `manifests/<id>.json` 是一个对象。以下是结构示例，地址、大小和摘要都是示意值，提交时须用自己 Release 的实值。

```json
{
  "id":"sample-sprite","name":"示例立绘","author":"Sample",
  "description":"读取 .vnfsprite 图像","homepage":"https://github.com/OWNER/sample-sprite",
  "license":"MIT","runtime":"python","trust_tier":"community","tags":["立绘","PNG"],
  "versions":[{
    "version":"0.1.0","min_api":"1.0",
    "download_url":"https://github.com/OWNER/sample-sprite/releases/download/v0.1.0/sample-sprite-v0.1.0.zip",
    "sha256":"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
    "size":12345,"changelog":"首次发布"
  }]
}
```

| 字段 | 规范 |
| --- | --- |
| `id`、`name`、`author`、`description` | 稳定的清单 ID、显示名称、作者与功能说明。文件名去掉 .json 后必须与 ID 一致 |
| `homepage`、`license`、`tags` | 可审阅的项目主页、许可证标识、字符串标签数组 |
| `runtime` | `python` 或 `bridge`，应与每个版本的包内清单一致。形态变化应在发布前单独审查 |
| `trust_tier` | `official` 官方维护；`verified` 已核验；`community` 社区投稿。源维护者负责标记，不由作者自行提级 |
| `versions` | 至少一项。每项必填字符串 `version`、`min_api`、`download_url`、`sha256`。摘要为 64 个十六进制字符；`size` 为 ZIP 实际字节数，`changelog` 为该版变更文字 |
| `dist/index.json` | UTF-8 对象，顶层 `schema:1`、`plugins:[...]`；数组元素就是上述作者清单，不按项目主页再跳转求包地址。空市场的完整索引是 `{"schema":1,"plugins":[]}` |

客户端按版本字符串中的数字段比较（例如 1.10 大于 1.9），优先选择宿主 API 可用的最新版本；若没有兼容版本则显示“不兼容”。推荐纯数字三段版本，不依赖预发布标签的 SemVer 优先级。已安装同版或更高版本时不提供降级按钮。索引大小上限 16 MiB，单个下载 ZIP 上限 256 MiB。

## 在本机验证自己的市场

下面从 MDK 输出生成一个真正可安装的本地索引。先按 [Python API 示例](PLUGIN_API_PYTHON.md) 生成 `$env:TEMP/sample-sprite`。在 VNForge 源码根目录运行：

```powershell
$pkg = Join-Path $env:TEMP "vnf-packages"
py -3.13 VNForge.py --plugin-verify "$env:TEMP/sample-sprite" --out $pkg
$zip = Get-Item (Join-Path $pkg "sample-sprite-v0.1.0.zip")
$record = @{
  id="sample-sprite"; name="本地示例"; author="Sample"; description="本机验收"
  homepage=""; license="GPL-3.0-or-later"; runtime="python"; trust_tier="community"; tags=@("示例")
  versions=@(@{version="0.1.0"; min_api="1.0"; download_url=([uri]$zip.FullName).AbsoluteUri
              sha256=(Get-FileHash $zip.FullName -Algorithm SHA256).Hash.ToLower(); size=$zip.Length})
}
$index = Join-Path $pkg "index.json"
[IO.File]::WriteAllText($index, (@{schema=1;plugins=@($record)} | ConvertTo-Json -Depth 6), [Text.UTF8Encoding]::new($false))
([uri]$index).AbsoluteUri
```

把最后一行输出的 `file:///...` 地址粘到“索引地址”，点“刷新市场”。修改索引摘要的一位再安装，即可检验宿主是否拒绝该包；用干净的测试插件进行此验证。恢复为正确摘要后可以正常安装。公开市场应使用 HTTPS；`file://` 用于本机测试。

## 信任、校验与下架

市场安装先校验整包 SHA-256，再检查解压路径、包内 ID、版本、运行形态和 API 兼容性，最后替换目标插件目录。校验失败不会用坏包覆盖原插件。哈希只证明下载包与所选索引一致；更换索引同时也意味着选择新的维护者。信任等级与形态是两个独立标记。对非官方 Bridge，客户端会在下载前提示第三方编译的 .exe/.dll、作者源码和杀毒软件拦截风险，需明确同意。Python 插件也会执行本地代码。“从本地 ZIP 安装”没有注册表提供的预期摘要，作者应另行发布可核对的哈希。

注册表维护者应拒绝恶意行为、伪造身份或信任等级、来源或许可证不清的二进制，以及未经授权的游戏资源和闭源 SDK。收到可信报告后可撤下相关版本、降级或移除记录，说明原因并保留纠正渠道。下架只影响后续刷新后的可见性，不会远程执行操作或删除用户已安装的插件；用户可在“已安装”页停用或卸载。

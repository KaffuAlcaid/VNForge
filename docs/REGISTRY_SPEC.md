# 去中心化插件市场注册表规范 v1

VNForge 插件市场采用「作者自托管 ZIP + 注册表集中索引 SHA-256」模式，默认公共索引源为：

```text
https://raw.githubusercontent.com/KaffuAlcaid/VNForge-registry/main/dist/index.json
```

## 发布与上架流程

1. 作者在插件仓库运行 `py -3.13 VNForge.py --plugin-verify <插件目录> --out <输出目录>` 生成标准 ZIP、实际字节数与 SHA-256
2. 为目标版本建立公开 GitHub Release 并上传原始 ZIP 资产（禁止使用平台自动打包源码压缩包，禁止同版本地址原地替换文件）
3. 向 [VNForge-registry](https://github.com/KaffuAlcaid/VNForge-registry) 提交只含 `manifests/<id>.json` 变更的 Pull Request（新插件 `trust_tier` 固定填 `"community"`，更新版本须保留全部历史条目）
4. 注册表 CI 自动校验 JSON Schema、权限策略、下载包哈希与包内清单一致性，合并 `main` 后由工作流聚合生成 `dist/index.json`

## 清单与索引数据结构

单个作者清单 `manifests/<id>.json` 示例：

```json
{
  "id": "sample-sprite",
  "name": "示例立绘",
  "author": "Sample",
  "description": "读取 .vnfsprite 图像",
  "homepage": "https://github.com/OWNER/sample-sprite",
  "license": "MIT",
  "runtime": "python",
  "trust_tier": "community",
  "tags": ["立绘", "PNG"],
  "versions": [{
    "version": "0.1.0",
    "min_api": "1.0",
    "download_url": "https://github.com/OWNER/sample-sprite/releases/download/v0.1.0/sample-sprite-v0.1.0.zip",
    "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
    "size": 12345,
    "changelog": "首次发布"
  }]
}
```

| 字段 | 约束与说明 |
| --- | --- |
| `id` | 清单文件名（不含 `.json`）须与 `id` 严格一致，匹配 `^[a-z0-9][a-z0-9_-]{1,63}$` 并避开 Windows 保留设备名 |
| `name`、`author`、`description`、`homepage`、`license`、`tags` | 展示名称、作者、功能描述、源码主页、分发协议与字符串标签数组 |
| `runtime` | `"python"` 或 `"bridge"`，须与包内 `plugin.json` 完全一致 |
| `trust_tier` | `"official"`（官方维护）、`"verified"`（已人工核验）或 `"community"`（社区投稿），仅注册表维护者可调整前两级 |
| `versions[]` | 必填 `version`、`min_api`、`download_url`、`sha256`（64 位 hex）、`size`（精确字节数）与 `changelog` |
| `dist/index.json` | 顶层 `{"schema": 1, "plugins": [...]}`，索引大小上限 16 MiB，单个 ZIP 上限 256 MiB |

客户端按版本号纯数字段降序比较（例如 `1.10 > 1.9`），优先选取 `min_api` 兼容当前宿主的最新版（无兼容版本提示「不兼容」，已装新版时不提供自动降级）

## 本机自建测试源

在 VNForge 源码目录运行以下脚本生成 `file://` 本地测试索引：

```powershell
$pkg = Join-Path $env:TEMP "vnf-packages"
py -3.13 VNForge.py --plugin-verify "$env:TEMP/sample-sprite" --out $pkg
$zip = Get-Item (Join-Path $pkg "sample-sprite-v0.1.0.zip")
$record = @{
  id = "sample-sprite"; name = "本地示例"; author = "Sample"; description = "本机验收"
  homepage = ""; license = "MIT"; runtime = "python"; trust_tier = "community"; tags = @("示例")
  versions = @(@{
    version = "0.1.0"; min_api = "1.0"; download_url = ([uri]$zip.FullName).AbsoluteUri
    sha256 = (Get-FileHash $zip.FullName -Algorithm SHA256).Hash.ToLower(); size = $zip.Length
  })
}
$index = Join-Path $pkg "index.json"
[IO.File]::WriteAllText($index, (@{schema = 1; plugins = @($record)} | ConvertTo-Json -Depth 6), [Text.UTF8Encoding]::new($false))
([uri]$index).AbsoluteUri
```

将输出的 `file:///...` 地址填入 VNForge「插件市场 → 索引地址」并点「刷新市场」，可通过故意改动 `sha256` 一位测试客户端拒绝篡改包机制

## 安全校验与下架准则

- **安装前强校验**：客户端下载 ZIP 后依次校验整包 SHA-256、路径安全、包内 `plugin.json` 一致性（`id` / `version` / `runtime` / `min_api`）后再原子替换插件目录。非官方 Bridge 安装前弹出外部二进制与杀软风险二次确认
- **准入红线**：注册表严禁收录恶意代码、伪造作者或信任等级、来源与许可不清的二进制、未经授权的游戏素材与闭源商业 SDK。违规版本一经核实立即从索引撤下（不影响用户本机已安装文件的手动停用与卸载控制）

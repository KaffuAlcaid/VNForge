# VNForge

视觉小说立绘解包、部件拼装与事件 CG 差分导出工具，提供桌面图形工作台。

**[下载 Windows 便携版](https://github.com/KaffuAlcaid/VNForge/releases/latest)** | [全部版本](https://github.com/KaffuAlcaid/VNForge/releases)

## 主要功能

- **封包直读与自动解包**：拖入游戏目录或资源封包即可直接读取立绘与 CG，无需预先手动拆包；遇到加密的 KiriKiri 封包时可自动完成动态解包，结束后直接进入工作台
- **图层自动对齐拼装**：自动读取游戏内置的坐标信息，将拆散的服装、表情、五官与配饰还原到画布对应位置；即使封包内文件名被哈希混淆，也能按图层尺寸自动匹配并隐藏乱码名称
- **立绘与 CG 一键切换**：顶栏随时在“立绘”与“CG”视图间切换，既支持单人立绘换装换表情，也支持分层事件 CG（含同框多角色各自独立切换表情差分）
- **实时预览与批量导出**：点击卡片即时换装换表情，按住 `Ctrl` 点击可叠加同组多层部件；支持导出单张 PNG（可选自动裁切透明白边）、保留图层结构的分层 PSD，或按当前组合、整组差分、整个角色加入队列批量导出

## 开始使用

Windows 便携版解压后直接运行 `VNForge.exe`（首次运行若遇 Windows SmartScreen 拦截提示，点击“更多信息”→“仍要运行”）。便携包已内置运行环境与解包组件，开箱即用，无需另行配置依赖。

1. **导入资源**：将游戏安装目录、单个资源封包或已解包图层文件夹直接拖入窗口（或点击右上角“打开”选择），打开后可在顶栏随时切换 `立绘` 与 `CG` 视图。
2. **拼装与导出**：左侧切换角色（或 CG 分组）及姿态，右侧点击卡片切换服装或表情，按住 `Ctrl` 点击可叠加同组部件；右下角可导出单张 PNG 或分层 PSD，也可通过 `+当前`、`+整组`、`+角色` 加入队列后批量导出。
3. **数据与迁移**：程序不会修改原游戏目录，也不写入系统注册表；偏好设置保存在同目录 `data/settings.ini`，解包文件与图像缓存按游戏目录名保存在 `data/<游戏目录名>/`。升级版本时保留 `data` 文件夹即可。

## 支持的游戏引擎

| 引擎 / 系列 | 常见封包与格式 | 支持说明 |
| --- | --- | --- |
| **KiriKiri 2 / KiriKiri Z** | `.xp3`、`TLG`、`PNG` | 未加密封包直接读取；加密的 32 位游戏支持动态解包并还原图层文件名 |
| **RealLive / SiglusEngine** | `.g00` | 直读人物立绘与事件 CG，自动识别全屏底图与局部表情差分（如 Key 社作品） |
| **WillPlus AdvHD** | `Graphic.arc`、`Chip*.arc`（`.pna`） | 直读人物立绘与高清分层事件 CG，支持同框多角色各自独立切换表情 |
| **Artemis Engine** | `.pfs` | 直读立绘与事件 CG 图层，自动关联角色名称 |
| **Circus** | `CRXB`、`CRXG`、`CRXD` | 直读 `AdvData/GRP` 立绘部件与事件 CG 差分（如《初音岛》系列） |
| **BGI / Ethornell** | `.arc` | 支持封包解析、立绘读取与 `CompressedBG` 图像解码 |
| **其他封包与已解包目录** | `.paz`、`.pak`、`.pck` 及图片文件夹 | 支持直接拖入已解包的 `PNG` / `BMP` / `WebP` / `TLG` 文件夹，以及多种常见传统封包 |

<details>
<summary>从源码运行与目录说明</summary>

需要 Windows 环境及 Python 3.11 或更高版本。

### 源码启动

```bash
# 安装依赖
pip install numpy Pillow PySide6

# 启动图形工作台（可选直接传入游戏目录或封包路径）
python VNForge.py
python VNForge.py "D:\Games\ExampleVN"
```

源码仓库不包含二进制解包工具。若需在源码环境下处理加密 KiriKiri 封包、BGI `CompressedBG` 或传统封包，可将配套工具仓库克隆至与本仓库平级的 `../VNForge-tools`（或放入项目根目录下的 `tools/`），启动时会自动识别，也可在右上角“设置”中手动指定路径：

```bash
git clone https://github.com/KaffuAlcaid/VNForge-tools.git ../VNForge-tools
```

### 数据目录结构

| 路径 | 说明 |
| --- | --- |
| `tools/` | 便携版内置（或源码环境手动放置）的辅助解包工具目录 |
| `data/settings.ini` | 界面偏好设置与工具路径配置 |
| `data/<游戏目录名>/unpacked/` | 解包后的原始图层与坐标文件 |
| `data/<游戏目录名>/cache/` | 无损图像与缩略图缓存（二次打开时直接加载） |
| `data/<游戏目录名>/maps/` | 动态解包时保存的哈希文件名映射表 |

</details>

## 文档与反馈

- [VNForge-tools 配套工具仓库](https://github.com/KaffuAlcaid/VNForge-tools)：源码环境所需的辅助解包组件及上游许可证说明
- [反馈问题](https://github.com/KaffuAlcaid/VNForge/issues/new)：请附系统版本、游戏名称或引擎类型、操作步骤及底部日志信息

## 许可与致谢

本项目源代码采用 [GNU General Public License v3.0](https://github.com/KaffuAlcaid/VNForge/blob/main/LICENSE)，由 [KaffuAlcaid](https://github.com/KaffuAlcaid) 开发维护。

VNForge 是独立开发的开源工具，与任何游戏开发商或发行商无隶属或合作关系。请在适用法律法规与软件许可协议允许的范围内，仅对本人合法持有使用权的游戏资源进行个人本地预览与整理。

便携版内置的独立解包程序保留各自上游开源协议：感谢 [YukiRinne/YuaExtract](https://github.com/YukiRinne/YuaExtract)（AGPL-3.0）提供的 KiriKiri 动态解包与文件名恢复支持，以及 [vn-tools/arc_unpacker](https://github.com/vn-tools/arc_unpacker)（GPL-3.0）提供的传统视觉小说封包解码支持。

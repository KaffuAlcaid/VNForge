# VNForge

视觉小说立绘解包、部件拼装与事件 CG 差分导出工具，提供桌面图形工作台。

**[下载 Full 完整版](https://github.com/KaffuAlcaid/VNForge/releases/latest/download/VNForge-Full.zip)** | **[下载 Pure 纯净版](https://github.com/KaffuAlcaid/VNForge/releases/latest/download/VNForge-Pure.zip)** | [扩展组件仓库 VNForge-tools](https://github.com/KaffuAlcaid/VNForge-tools) | [全部版本](https://github.com/KaffuAlcaid/VNForge/releases)

## 主要功能

- **封包直读与自动解包**：拖入游戏目录或资源封包即可直接读取立绘与 CG，无需预先手动拆包；配合扩展组件时可自动对加密 KiriKiri 封包进行动态解包，结束后直接进入工作台
- **图层自动对齐拼装**：自动读取游戏内置的坐标信息，将拆散的服装、表情、五官与配饰还原到画布对应位置；即使封包内文件名被哈希混淆，也能按图层尺寸自动匹配并隐藏乱码名称
- **立绘与 CG 一键切换**：顶栏随时在“立绘”与“CG”视图间切换，既支持单人立绘换装换表情，也支持分层事件 CG（含同框多角色各自独立切换表情差分）
- **实时预览与批量导出**：点击卡片即时换装换表情，按住 `Ctrl` 点击可叠加同组多层部件；支持导出单张 PNG（可选自动裁切透明白边）、保留图层结构的分层 PSD，或按当前组合、整组差分、整个角色加入队列批量导出

## 开始使用

Release 页面同时提供 **Pure（纯净版）** 与 **Full（完整版）** 两种便携包，均已内置运行环境，解压后运行 `VNForge.exe` 即可（首次运行若遇 Windows SmartScreen 提示，点击“更多信息”→“仍要运行”）：

| 版本 | 适用场景 | 包含内容 | 特点 |
| --- | --- | --- | --- |
| **Pure（纯净版）** | 处理已解包散件、标准封包及内置解析器可直读的游戏（如未加密 `.xp3`、`TLG`、`G00`、AdvHD、Favorite FVP、Escude、Softpal PGD、Nitroplus NPA、工画堂 HyPack、Artemis、Circus 等） | 100% 纯 Python 打包的桌面主程序，**不含任何第三方 `.exe` / `.dll`** | 体积更小、**彻底零杀软误报**、不依赖任何外部二进制组件 |
| **Full（完整版）** | 需要一站式处理加密封包（如 KiriKiri Hxv4 动态解包、BGI `CompressedBG` 等特殊封包）的玩家 | 纯净版主程序 + 构建时打包进 `tools/` 的原生 Windows 解包组件 | **解压即用**，从动态拆包到立绘导出均可离线完成 |

> [!WARNING]
> **杀毒软件报毒提示**：Full（完整版）内置的第三方组件 `YuaExtract` 在解包加密 KiriKiri 游戏时，需要启动游戏并通过 Microsoft Detours 向游戏进程注入挂钩 DLL（`Cxdec*.dll`）读取内存解密流。Windows Defender、火绒、360 等杀毒软件的启发式扫描常将此类“进程注入”工具误报为木马或风险程序并静默隔离 DLL，导致动态解包失败。
> - **对杀软敏感或无需解加密 KiriKiri 游戏**：请直接下载 **Pure（纯净版）**，完全不含任何注入模块，不会触发报毒。
> - **使用 Full（完整版）**：建议解压前将存放目录（或 `VNForge/tools/` 文件夹）加入杀毒软件的**排除项（白名单）**。所有第三方 `.exe` 与 `.dll` 的开源出处及 SHA-256 校验值均公开在 [VNForge-tools](https://github.com/KaffuAlcaid/VNForge-tools)。

### 基本操作

1. **导入资源**：将游戏安装目录、单个资源封包或已解包图层文件夹直接拖入窗口（或点击右上角“打开”选择），打开后可在顶栏随时切换 `立绘` 与 `CG` 视图。
2. **拼装与导出**：左侧切换角色（或 CG 分组）及姿态，右侧点击卡片切换服装或表情，按住 `Ctrl` 点击可叠加同组部件；右下角可导出单张 PNG 或分层 PSD，也可通过 `+当前`、`+整组`、`+角色` 加入队列后批量导出。
3. **数据与迁移**：程序不会修改原游戏目录，也不写入系统注册表；偏好设置保存在同目录 `data/settings.ini`，解包文件与图像缓存按游戏目录名保存在 `data/<游戏目录名>/`。升级时保留 `data/` 与 `plugins/`，即可保留原有设置、游戏缓存与已安装插件。

### Pure（纯净版）使用与扩展攻略

下载 **Pure（纯净版）** 后：

1. **直接打开内置支持的游戏**：未加密 KiriKiri（`.xp3` / `TLG`）、Key 社等 `G00`、Favorite / FVP（`graph_bs.bin` / `graph_vis*.bin`）、Escude（`st.bin` / `ev.bin`）、Softpal（`st.pac` / `ev.pac`）、Nitroplus 旧版 `NPA`（`cg.npa` / `cgex.npa`）、工画堂 `HyPack`（`EVCG.PAK` / `EVBG.PAK`）、WillPlus AdvHD（`Graphic.arc` / `Chip*.arc`）、Artemis（`.pfs`）、Circus 等引擎均由内置纯 Python 解析器直读，直接拖入游戏文件夹即可，无需任何额外组件。
2. **配合其他拆包工具使用**：若你习惯自己用 GARbro 等工具预先拆包，直接将拆出来的图层文件夹（含 `PNG` / `TLG` / `BMP` / `WebP` 及坐标表）拖入 Pure 版窗口，即可正常自动对齐拼装与批量导出。
3. **按需升级补装扩展组件**：后续若遇到加密 KiriKiri 封包或 BGI `CompressedBG` 图像，无需重下整个软件，任选一种方式即可：
   - **放入 `tools/` 目录自动识别**：前往 [VNForge-tools Releases](https://github.com/KaffuAlcaid/VNForge-tools/releases) 下载全量包 `VNForge-tools.zip`（或只下不含注入组件的 `arc_unpacker.zip`），解压到 `VNForge/tools/` 目录下（保持 `tools/YuaExtract/YuaExtract.exe` 或 `tools/arc_unpacker/arc_unpacker.exe` 结构），重启后即与 Full 版完全一致。
   - **关联电脑上已有的工具**：如果你电脑里本来就有 `YuaExtract.exe` 或 `arc_unpacker.exe`，点击 VNForge 右上角齿轮“设置”，手动指定对应 `.exe` 的路径即可直接调用。

## 插件生态与插件市场

在顶栏点击“插件”打开插件中心。“已安装”页可从本地 ZIP 安装插件，也可启用、配置、重新扫描或卸载。切到“插件市场”后，点击“刷新市场”才会读取索引；支持更换索引地址、搜索、安装和更新。插件包由作者自行托管，市场安装会校验 SHA-256。启动、识别、解包和导出默认离线。启用导出插件后，可在工作台右下角的“扩展”中导出当前组合或队列。

开发者可用 `py -3.13 VNForge.py --plugin-init my-plugin` 创建插件，再用 `--plugin-test` 调试、`--plugin-verify` 打包。参见[架构与兼容承诺](docs/PLUGIN_ARCHITECTURE.md)、[Python API 与可运行示例](docs/PLUGIN_API_PYTHON.md)、[Bridge 子进程协议](docs/PLUGIN_BRIDGE_SPEC.md)和[注册表与插件发布规范](docs/REGISTRY_SPEC.md)。

## 支持的游戏引擎

| 引擎 / 系列 | 常见封包与格式 | Pure（纯净版） | Full（完整版） | 说明 |
| --- | --- | --- | --- | --- |
| **KiriKiri 2 / KiriKiri Z（未加密）** | `.xp3`、`TLG`、`PNG` | 原生直读 | 原生直读 | 直接读取封包内立绘、事件 CG 与图层坐标表 |
| **KiriKiri 2 / KiriKiri Z（加密）** | 带 Hxv4 / `.sig` 保护的 `.xp3` | 需补装 `YuaExtract` | 开箱支持 | 针对 32 位加密主程序动态解包并自动恢复哈希文件名 |
| **RealLive / SiglusEngine** | `.g00` | 原生直读 | 原生直读 | 自动识别人物立绘与全屏事件 CG 并叠加局部表情差分（如 Key 社作品） |
| **WillPlus AdvHD** | `Graphic.arc`、`Chip*.arc`（`.pna`） | 原生直读 | 原生直读 | 直读人物立绘与高清分层事件 CG，支持同框多角色各自独立切换表情 |
| **Favorite / FVP** | `graph_bs.bin`、`graph_vis*.bin`、`graph_sd.bin`（`hzc1` / `NVSG`） | 原生直读 | 原生直读 | 直读人物立绘（支持服装、远近尺寸与多帧表情联动切换，自动合并重复别名）与高清事件 CG（如《樱花，萌放。》《五彩斑斓的世界》系列） |
| **Escude** | `st.bin`、`ev.bin`（`ESC-ARC2` / `LSF`） | 原生直读 | 原生直读 | 直读高清分层立绘、腮红叠加与多人表情事件 CG（如《废村少女》系列） |
| **Softpal / Hearts** | `st.pac`、`ev.pac`、`sd.pac`（`GE` / `PGD3`） | 原生直读 | 原生直读 | 直读 `GE` 底图并自动还原叠加 `PGD3` 局部表情与事件 CG 差分（如《夏色心跳日志》等） |
| **工画堂 HyPack** | `EVCG.PAK`、`EVBG.PAK`（含 `EyeAnime` / `FeaAnime` / `0x0102`） | 原生直读 | 原生直读 | 自动对齐立绘眨眼与羽翼动态部件，原生解压 `EVBG.PAK` 事件 CG（如《交响乐之雨》爱藏版） |
| **Nitroplus 旧版 NPA** | `cg.npa`、`cgex.npa` | 原生直读 | 原生直读 | 直读人物立绘变体与事件 CG，自动对比并保留 `cgex.npa` 异服版本（如旧 PC 版《命运石之门》） |
| **Artemis Engine** | `.pfs` | 原生直读 | 原生直读 | 直读立绘与事件 CG 图层，自动关联角色名称 |
| **Circus** | `CRXB`、`CRXG`、`CRXD` | 原生直读 | 原生直读 | 直读 `AdvData/GRP` 立绘部件与事件 CG 差分（如《初音岛》系列） |
| **BGI / Ethornell** | `data02*.arc`（`PackFile` / `BURIKO ARC20`） | 未压缩图片直读 | 开箱支持 | 支持立绘与事件 CG 归组；含 `CompressedBG` 编码的图像通过 `arc_unpacker` 解码并自动缓存（如枕社《向日葵教会》《樱之诗》等） |
| **已解包目录与传统封包** | 图片文件夹、`.paz`、`.pak`、`.pck` | 图片文件夹直读 | 开箱支持 | 已解包 `PNG`/`BMP`/`WebP`/`TLG` 目录原生直读；传统封包通过 `arc_unpacker` 拆解 |

> [!NOTE]
> 部分游戏的人物服装可能会被错误归类到“姿态”中，正在想办法解决，请见谅。

<details>
<summary>从源码运行与本地打包说明</summary>

需要 Windows 环境及 Python 3.11 或更高版本。以下命令使用 Windows Python 3.13 启动器。联网获取解包组件仅在准备阶段执行。

### 源码启动

```bash
# 安装运行依赖
py -3.13 -m pip install numpy Pillow PySide6

# 启动图形工作台（等同 Pure 纯净版能力）
py -3.13 VNForge.py

# （可选）按 tools.json 自动拉取并校验 SHA-256 安装扩展解包组件，无需 git clone 整个工具仓库
py -3.13 scripts/fetch_tools.py
```

### 本地打包 Pure 与 Full 便携版

```bash
py -3.13 -m pip install pyinstaller

# 仅打包零外部二进制的 Pure 纯净版
py -3.13 scripts/build_dist.py --edition pure

# 先拉取校验扩展组件，再同时打包 Pure 与 Full 两个版本
py -3.13 scripts/fetch_tools.py --dest build_tools
py -3.13 scripts/build_dist.py --edition both --tools-dir build_tools
```

### 运行期目录结构

| 路径 | 说明 |
| --- | --- |
| `tools/` | Full 版内置（或 Pure 版按需放入）的外部解包工具目录 |
| `plugins/<id>/` | 已安装插件的清单、代码与自带资源 |
| `data/settings.ini` | 界面偏好设置与自定义工具路径配置 |
| `data/<游戏目录名>/unpacked/` | 解包后的原始图层与坐标文件 |
| `data/<游戏目录名>/cache/` | 无损图像与缩略图缓存（二次打开时直接命中） |
| `data/<游戏目录名>/maps/` | 动态解包时保存的哈希文件名映射表 |

</details>

## 文档与反馈

- [VNForge-tools 扩展组件仓库](https://github.com/KaffuAlcaid/VNForge-tools)：第三方 `.exe` / `.dll` 来源说明、SHA-256 校验清单与单项组件下载
- [反馈问题](https://github.com/KaffuAlcaid/VNForge/issues/new)：请附系统版本、使用版本（Pure / Full）、游戏引擎类型、操作步骤及底部日志信息

## 许可与致谢

本项目源代码采用 [GNU General Public License v3.0](https://github.com/KaffuAlcaid/VNForge/blob/main/LICENSE)，由 [KaffuAlcaid](https://github.com/KaffuAlcaid) 开发维护。

VNForge 是独立开发的开源工具，与任何游戏开发商或发行商无隶属或合作关系。请在适用法律法规与软件许可协议允许的范围内，仅对本人合法持有使用权的游戏资源进行个人本地预览与整理。

Full 版附带的独立外部程序保留各自上游开源协议：感谢 [YukiRinne/YuaExtract](https://github.com/YukiRinne/YuaExtract)（AGPL-3.0）提供的 KiriKiri 动态解包与文件名恢复支持，以及 [vn-tools/arc_unpacker](https://github.com/vn-tools/arc_unpacker)（GPL-3.0）提供的传统视觉小说封包解码支持。

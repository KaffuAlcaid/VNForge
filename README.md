# VNForge

视觉小说立绘解包、部件拼装与事件 CG 差分导出工具，提供桌面图形工作台

**[下载 Full 完整版](https://github.com/KaffuAlcaid/VNForge/releases/latest/download/VNForge-Full.zip)** | **[下载 Pure 纯净版](https://github.com/KaffuAlcaid/VNForge/releases/latest/download/VNForge-Pure.zip)** | [扩展组件仓库 VNForge-tools](https://github.com/KaffuAlcaid/VNForge-tools) | [全部版本](https://github.com/KaffuAlcaid/VNForge/releases)

## 主要功能

- **封包直读与自动解包**：拖入游戏目录或资源封包直接读取立绘与 CG。配合扩展组件可处理加密 KiriKiri 动态解包与 `CompressedBG` 转码
- **图层自动对齐拼装**：读取游戏内置坐标表，将拆散的服装、表情、五官与配饰还原到画布对应位置。遇到哈希混淆文件名时按尺寸与轮廓自动匹配并隐藏乱码名称
- **立绘与 CG 一键切换**：顶栏切换 `立绘` 与 `CG` 视图，支持单人换装换表情及同框多角色独立切换表情的分层事件 CG
- **实时预览与批量导出**：点击卡片即时换装换表情，按住 `Ctrl` 点击叠加同组多层部件。支持导出单张 PNG（可选自动裁切透明边）、保留图层结构的分层 PSD，或按当前组合、整组差分、整个角色加入队列批量导出

## 开始使用

Release 页面提供 **Pure（纯净版）** 与 **Full（完整版）** 两种便携包，解压后运行 `VNForge.exe`（首次若遇 Windows SmartScreen 拦截，点击「更多信息」→「仍要运行」）

| 版本 | 适用场景 | 包含内容 | 特点 |
| --- | --- | --- | --- |
| **Pure（纯净版）** | 处理已解包散件、标准封包及内置直读引擎（未加密 `.xp3`、`TLG`、`G00`、AdvHD、FVP、Escude、PGD、NPA、HyPack、Artemis、Circus 等） | 纯 Python 打包主程序，不含第三方 `.exe` / `.dll` | 体积更小，无外部二进制，无杀软误报 |
| **Full（完整版）** | 需一站处理加密 KiriKiri 动态解包或 BGI `CompressedBG` 等特殊封包 | 纯净版主程序 + `tools/` 原生解包组件 | 解压即用，支持离线调用外部解包工具 |

> [!WARNING]
> Full 版内置 `YuaExtract` 解包加密 KiriKiri 时会通过 Detours 向游戏进程注入 `Cxdec*.dll`，部分杀毒软件可能误报拦截
> - 不解加密 KiriKiri 或对杀软敏感：直接使用 **Pure 版**
> - 使用 **Full 版**：解压前将存放目录或 `VNForge/tools/` 加入杀软排除项，组件来源与 SHA-256 见 [VNForge-tools](https://github.com/KaffuAlcaid/VNForge-tools)

### 基本操作

1. **导入资源**：将游戏安装目录、单个封包或已解包目录拖入窗口（或点击右上角「打开」），顶栏切换 `立绘` 与 `CG`
2. **拼装与导出**：左侧切换角色（或 CG 分组）与姿态，右侧切换服装与表情（`Ctrl` + 点击叠加同组部件），右下角导出 PNG / 分层 PSD 或点击 `+当前`、`+整组`、`+角色` 批量队列导出
3. **数据与迁移**：程序只读访问原游戏目录，不写入系统注册表。设置保存在同目录 `data/settings.ini`，解包数据与缓存保存在 `data/<游戏目录名>/`。升级保留 `data/` 与 `plugins/` 即可延续配置与已装插件

### Pure（纯净版）扩展方式

1. **内置直读**：未加密 KiriKiri（`.xp3` / `TLG`）、RealLive / Siglus `.g00`、FVP、Escude、Softpal、Nitroplus 旧版 `NPA`、工画堂 `HyPack`、AdvHD、Artemis、Circus 直接拖入游戏目录即可读取
2. **接管已拆包散件**：将 GARbro 等工具拆出的图层目录（含 `PNG` / `TLG` / `BMP` / `WebP` 与坐标表）拖入窗口，自动对齐拼装并导出
3. **按需补装 `tools/` 组件**：
   - 前往 [VNForge-tools Releases](https://github.com/KaffuAlcaid/VNForge-tools/releases) 下载 `VNForge-tools.zip`（或无注入的 `arc_unpacker.zip`），解压至 `VNForge/tools/` 并保持 `tools/YuaExtract/YuaExtract.exe`、`tools/arc_unpacker/arc_unpacker.exe` 结构
   - 若本机已有上述工具，在右上角「设置」中指定可执行文件路径即可直接调用

## 插件生态与插件市场

顶栏点击「插件」进入插件中心：
- **已安装**：从本地 ZIP 安装插件，控制启用、配置、重载或卸载
- **插件市场**：点击「刷新市场」拉取索引，默认索引源自 [VNForge-registry](https://github.com/KaffuAlcaid/VNForge-registry)，支持更换索引地址、搜索、安装（全程校验 SHA-256）与更新
- **扩展导出**：启用导出插件后，右下角「扩展」菜单支持导出当前画面或整条队列

开发者可通过 `py -3.13 VNForge.py --plugin-init <目录>` 生成插件脚手架，配合 `--plugin-test` 与 `--plugin-verify` 完成本地联调打包。具体规范见：
- [插件架构与兼容性承诺](docs/PLUGIN_ARCHITECTURE.md)
- [Python 插件 API v1.0](docs/PLUGIN_API_PYTHON.md)
- [Bridge CLI 协议 v1](docs/PLUGIN_BRIDGE_SPEC.md)
- [去中心化插件市场注册表规范](docs/REGISTRY_SPEC.md)

## 支持的游戏引擎

| 引擎 / 系列 | 常见封包与格式 | Pure（纯净版） | Full（完整版） | 说明 |
| --- | --- | --- | --- | --- |
| **KiriKiri 2 / Z（未加密）** | `.xp3`、`TLG`、`PNG` | 原生直读 | 原生直读 | 直接读取封包内立绘、CG 与坐标表 |
| **KiriKiri 2 / Z（加密）** | Hxv4 / `.sig` 保护 `.xp3` | 需补装 `YuaExtract` | 开箱支持 | 针对 32 位加密主程序动态提取，支持多封包（如 `char` + `parts`）合并归档与还原真名目录接管 |
| **RealLive / SiglusEngine** | `.g00` | 原生直读 | 原生直读 | 自动拆分全身立绘、服装与多帧表情 / 口型 / 腮红差分，支持事件 CG 叠加 |
| **WillPlus AdvHD** | `Graphic.arc`、`Chip*.arc`（`.pna`） | 原生直读 | 原生直读 | 直读立绘与分层事件 CG，支持同框多角色独立切换表情 |
| **Favorite / FVP** | `graph_bs.bin`、`graph_vis*.bin`、`graph_sd.bin`（`hzc1` / `NVSG`） | 原生直读 | 原生直读 | 立绘支持服装、远近尺寸与多帧表情联动切换 |
| **Escude** | `st.bin`、`ev.bin`（`ESC-ARC2` / `LSF`） | 原生直读 | 原生直读 | 直读分层立绘、腮红叠加与多人表情 CG |
| **Softpal / Hearts** | `st.pac`、`ev.pac`、`sd.pac`（`GE` / `PGD3`） | 原生直读 | 原生直读 | 直读 `GE` 底图并自动还原 `PGD3` 局部表情与 CG 差分 |
| **工画堂 HyPack** | `EVCG.PAK`、`EVBG.PAK`（含 `EyeAnime` / `FeaAnime` / `0x0102`） | 原生直读 | 原生直读 | 自动对齐眨眼与羽翼动态部件，原生解压 `EVBG.PAK` |
| **Nitroplus 旧版 NPA** | `cg.npa`、`cgex.npa` | 原生直读 | 原生直读 | 直读人物立绘变体与 CG，自动对比保留 `cgex.npa` 异服 |
| **Artemis Engine** | `.pfs` | 原生直读 | 原生直读 | 直读立绘与事件 CG 图层，自动关联角色名称 |
| **Circus** | `CRXB`、`CRXG`、`CRXD` | 原生直读 | 原生直读 | 直读 `AdvData/GRP` 立绘部件与事件 CG 差分 |
| **BGI / Ethornell** | `data02*.arc`（`PackFile` / `BURIKO ARC20`） | 未压缩图片直读 | 开箱支持 | 支持归组，`CompressedBG` 通过 `arc_unpacker` 转码并写入完成标记缓存 |
| **传统商业封包与散件** | 图片目录、`.cpz`、`.lpk`、`.pack`、`.int` / `.hg3`、`.ypf`、`.afa` / `.qnt`、`.rct` / `.rc8`、`.paz` / `.pak` / `.pck` | 图片目录直读 | 开箱支持 | 已解包散件目录直接读取，商业封包按文件头精确路由至 `arc_unpacker` 解码 |
| **E-mote / PSB（Unity）** | `.psb`、`.pimg`、`.mmo`、Unity `AssetBundle` / `.assets` | 需安装插件 | 需安装插件 | 通过 [vnforge-psb-emote](https://github.com/KaffuAlcaid/vnforge-psb-emote) 插件提供解码渲染支持 |

> [!NOTE]
> 部分冷门变体游戏的服装命名可能被归入「姿态」下拉菜单，遇到识别偏差可通过 Issues 附文件结构反馈

<details>
<summary>从源码运行与本地打包说明</summary>

环境要求：Windows、Python 3.11+（以下命令使用 `py -3.13` 启动器）

### 源码启动

```powershell
py -3.13 -m pip install numpy Pillow PySide6

# 启动工作台（等同 Pure 版能力）
py -3.13 VNForge.py

# 按 tools.json 拉取并校验 SHA-256 安装扩展组件
py -3.13 scripts/fetch_tools.py
```

### 本地打包 Pure 与 Full 便携版

```powershell
py -3.13 -m pip install pyinstaller

# 仅打包 Pure 纯净版
py -3.13 scripts/build_dist.py --edition pure

# 拉取外部工具后同时打包 Pure 与 Full
py -3.13 scripts/fetch_tools.py --dest build_tools
py -3.13 scripts/build_dist.py --edition both --tools-dir build_tools
```

### 运行期目录结构

| 路径 | 说明 |
| --- | --- |
| `tools/` | Full 版内置或 Pure 版按需补装的外部解包工具目录 |
| `plugins/<id>/` | 已安装插件的清单、代码与自带资源 |
| `data/settings.ini` | 界面偏好设置与工具路径配置 |
| `data/<游戏目录名>/unpacked/` | 解包后的原始图层、坐标表与 `.vnforge_done.json` 完成标记 |
| `data/<游戏目录名>/cache/` | 无损图像与缩略图缓存 |
| `data/<游戏目录名>/maps/` | 动态解包保留的哈希文件名映射表 |

</details>

## 文档与反馈

- [VNForge-tools 扩展组件仓库](https://github.com/KaffuAlcaid/VNForge-tools)：第三方工具源码来源、SHA-256 清单与独立下载
- [反馈问题](https://github.com/KaffuAlcaid/VNForge/issues/new)：提交请附系统版本、Pure / Full 版本、引擎类型、复现步骤与底部日志

## 许可与致谢

- 源码采用 [GNU General Public License v3.0](https://github.com/KaffuAlcaid/VNForge/blob/main/LICENSE)，由 [KaffuAlcaid](https://github.com/KaffuAlcaid) 维护
- 本工具与任何游戏开发商或发行商无关，请仅在合法许可范围内用于个人本地资源预览与整理
- 感谢 [YukiRinne/YuaExtract](https://github.com/YukiRinne/YuaExtract)（AGPL-3.0）与 [vn-tools/arc_unpacker](https://github.com/vn-tools/arc_unpacker)（GPL-3.0）提供的上游解包支持

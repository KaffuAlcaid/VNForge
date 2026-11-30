# VNForge

视觉小说立绘解包、图层还原与事件 CG 差分导出工具，提供桌面图形工作台。

**[下载 Windows 便携版](https://github.com/KaffuAlcaid/VNForge/releases)** | [配套工具仓库 VNForge-tools](https://github.com/KaffuAlcaid/VNForge-tools) | [全部版本](https://github.com/KaffuAlcaid/VNForge/releases)

## 主要功能

- **多引擎封包与图像直读**：内置 KiriKiri（`.xp3` / `TLG0` / `TLG5` / `TLG6`）、RealLive / SiglusEngine（`.g00` v0 / v1 / v2）、Circus（`CRXB` / `CRXG` / `CRXD`）、Artemis Engine（`.pfs` PF8）、WillPlus AdvHD（`Graphic.arc` / `.pna`）及 BGI / Ethornell（`PackFile` / `BURIKO ARC20`）解析器；未加密封包与原生立绘库后台直接读取，无需预先手动拆包
- **加密封包动态提取接管**：识别到带 Hxv4 索引或 `.sig` 签名保护的 KiriKiri 封包时，自动匹配 32 位游戏主程序与目标封包，一键拉起外部提取器并实时监听写出目录，提取完成后自动归档数据、采集名称映射并进入工作台
- **坐标表解析与两级图层还原**：兼容 UTF-8、UTF-16、CP932、GB18030 及 KiriKiri `\xfe\xfe` 压缩文本格式的 `#layer_type` 坐标表；优先结合脚本摘要核验与 StringHash 映射精确对齐 `layer_id`，缺失明文文件名时自动降级按 `(width, height)` 尺寸指纹匹配候选部件
- **立绘与事件 CG 一键切换**：顶栏支持在“立绘”与“CG”模式间原地切换（如 KiriKiri 自动切换 `fgimage.xp3` 与 `evimage.xp3`，G00 按二进制区域头与透明扫描线分片结构自动区分镂空人物立绘与全屏事件 CG 并叠加局部差分块）
- **可视化拼装与批量队列导出**：支持服装、表情、五官及饰品分组试装（未还原的哈希文件名自动隐藏乱码，仅在悬停提示中展示）；支持单张导出 PNG（可选自动裁切四周透明边）、保留图层分组结构的分层 PSD v1 导出，以及按当前组合、当前组全部差分或整个角色全部姿态并发批量导出

## 开始使用

Windows 便携版解压后直接运行 `VNForge.exe`（首次运行若遇 Windows SmartScreen 拦截提示，点击“更多信息”→“仍要运行”）。便携发行包已内置 Python 运行环境与 `tools/` 外部辅助组件，无需另行配置依赖。

1. **导入资源**：将游戏安装目录、单个资源封包或已解包图层目录直接拖入窗口（或点击右上角“打开”选择），程序会自动判断原地直解或进入加密封包动态提取流程；打开游戏后可在顶栏随时切换 `立绘` 与 `CG` 视图。
2. **拼装与导出**：左侧切换角色（或 CG 分组）及姿态，右侧点击卡片切换服装或表情，按住 `Ctrl` 点击可叠加同组多层部件；底部可导出单张 PNG 或分层 PSD，也可通过 `+当前`、`+整组`、`+角色` 将组合加入队列后批量导出。
3. **数据与迁移**：程序不在原游戏目录内残留解包文件，也不写入系统注册表；偏好设置保存在同目录 `data/settings.ini`，解包产物、RGBA 转码缓存与 StringHash 映射均按游戏根目录名隔离保存在 `data/<游戏目录名>/`。升级版本时保留 `data` 文件夹即可。

<details>
<summary>从源码运行与目录结构说明</summary>

需要 Windows 环境及 Python 3.11 或更高版本。主仓库保持 100% 纯 Python 源码，运行期不进行任何联网下载。

### 源码启动

```bash
# 安装运行依赖
pip install numpy Pillow PySide6

# 启动图形工作台（可选直接传入游戏目录或封包路径）
python VNForge.py
python VNForge.py "D:\Games\ExampleVN"
```

若需处理加密 KiriKiri 封包或解码 BGI `CompressedBG` 条目，请将配套工具仓库克隆至与本仓库平级的 `../VNForge-tools`（或放入项目根目录下的 `tools/`），程序启动后会自动离线探测（也可在右上角“设置”中手动指定可执行文件路径）：

```bash
git clone https://github.com/KaffuAlcaid/VNForge-tools.git ../VNForge-tools
```

使用 PyInstaller 或 Nuitka 打包离线便携版时，将 `VNForge-tools` 中的内容合并至构建输出目录的 `tools/` 文件夹即可。

### 运行期目录结构

| 路径 | 说明 |
| --- | --- |
| `tools/`（或 `../VNForge-tools/`） | 外部原生辅助解包组件目录（源码仓库默认忽略，打包便携版时合并） |
| `data/settings.ini` | 工作台偏好设置（透明边裁切、StringHash 开关、并发进程数与工具路径） |
| `data/<游戏目录名>/unpacked/` | 静态直解或动态提取归档后的封包原始图层与坐标表 |
| `data/<游戏目录名>/cache/` | 解码后的无损 RGBA 图像缓存与缩略图缓存（二次打开时直接命中） |
| `data/<游戏目录名>/maps/` | 动态提取时自动收集并持久化的 StringHash 明文路径映射表 |

</details>

## 文档与反馈

- [VNForge-tools 配套组件仓库](https://github.com/KaffuAlcaid/VNForge-tools)：外部动态提取器与静态解包组件说明及上游许可证声明
- [反馈问题](https://github.com/KaffuAlcaid/VNForge/issues/new)：请附系统版本、目标游戏引擎类型、操作步骤及底部日志信息

## 许可与致谢

本项目源代码采用 [GNU General Public License v3.0](https://github.com/KaffuAlcaid/VNForge/blob/main/LICENSE)，由 [KaffuAlcaid](https://github.com/KaffuAlcaid) 开发维护。

VNForge 是独立开发的开源工具，与任何游戏开发商或发行商无隶属或合作关系。请在适用法律法规与软件许可协议允许的范围内，仅对本人合法持有使用权的游戏资源进行个人本地预览与整理。

便携包可选调用的独立外部程序保留各自上游开源协议：感谢 [YukiRinne/YuaExtract](https://github.com/YukiRinne/YuaExtract)（AGPL-3.0）提供的 KiriKiri 动态提取与哈希恢复支持，以及 [vn-tools/arc_unpacker](https://github.com/vn-tools/arc_unpacker)（GPL-3.0）提供的传统视觉小说封包解码支持。

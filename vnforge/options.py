from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from . import ISSUES_URL, RELEASES_URL, REPO_URL, TOOLS_REPO_URL, __version__
from .intake import Job, auto_workers
from .media import cache_dir, data_root, folder_tag, project_data_dir, unpacked_dir
from .toolkit import PACKAGES, default_tools_dir, probe_tool
from .widgets import btn, icon


class Preferences:
    def __init__(self):
        ini_path = data_root() / "settings.ini"
        ini_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings = QSettings(str(ini_path), QSettings.Format.IniFormat)

    def get(self, key: str, default: str = "") -> str:
        return self.settings.value(key, default, type=str)

    def set(self, key: str, value) -> None:
        self.settings.setValue(key, str(value))

    def workers(self) -> int:
        try:
            raw = int(self.get("parallelism", "0"))
        except ValueError:
            raw = 0
        return max(1, min(61, raw or auto_workers()))

    def timeout(self) -> int:
        try:
            raw = int(self.get("timeout", "120"))
        except ValueError:
            raw = 120
        return max(10, min(3600, raw))

    def trim_enabled(self) -> bool:
        return self.get("trim", "0") == "1"

    def stringhash_enabled(self) -> bool:
        return self.get("stringhash", "1") != "0"

    def custom_tool(self, adapter: str) -> str:
        return self.get(f"tool_{adapter}", "").strip()

    def tools_dir(self) -> str:
        return self.get("tools_dir", "").strip()

    def resolve_tool(self, adapter: str) -> Path | None:
        return probe_tool(
            adapter,
            custom_path=self.custom_tool(adapter) or None,
            extra_dir=self.tools_dir() or None,
        )

    def job(
        self,
        source,
        archive: Path | None = None,
        capture: bool | None = None,
        game: Path | None = None,
    ) -> Job:
        mode = source.kind
        use_capture = self.stringhash_enabled() if capture is None else bool(capture)
        tag = getattr(source, "selected_name", "") or folder_tag(source.path)
        proj_dir = project_data_dir(tag)

        job = Job(
            source.path,
            workers=self.workers(),
            timeout=self.timeout(),
            cache=cache_dir(tag),
            project_dir=proj_dir,
            stringhash=use_capture,
            tools_dir=self.tools_dir(),
            asset_mode=getattr(source, "asset_mode", "sprite"),
        )
        if mode == "image":
            job.root = source.path.parent
            job.selected_file = source.path
        elif mode in (
            "circus",
            "g00",
            "bgi",
            "pna",
            "artemis",
            "fvp",
            "escude",
            "npa",
            "hypack",
            "pgd",
        ):
            job.mode = mode
            job.containers = source.containers
            if mode == "bgi":
                resolved = self.resolve_tool("static_cli")
                if resolved:
                    job.tool = str(resolved)
        elif mode in ("ext_decoder", "ext_archive"):
            job.mode = mode
            job.adapter = getattr(source, "plugin_id", "")
            job.reader_index = source.reader_index
            job.containers = source.containers
        elif mode in ("dynamic", "static"):
            chosen = archive or source.archives[0]
            job.mode = mode
            job.archive = chosen
            job.game = game or (source.games[0] if source.games else None)
            adapter_key = "dynamic_kirikiri" if mode == "dynamic" else "static_cli"
            resolved = self.resolve_tool(adapter_key)
            if resolved:
                job.tool = str(resolved)
            job.root = unpacked_dir(tag, chosen.stem)
            if mode == "dynamic":
                if not job.game:
                    raise ValueError("该加密封包需要原游戏 EXE 配合，请打开游戏安装目录。")
                job.staging = job.game.parent / "Extractor_Output" / chosen.stem
        return job


class SettingsDialog(QDialog):
    def __init__(self, prefs: Preferences, parent=None):
        super().__init__(parent)
        self.prefs = prefs
        self.setWindowTitle("设置")
        self.setMinimumWidth(500)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        title_row = QHBoxLayout()
        title = QLabel("设置")
        title.setObjectName("section")
        title_row.addWidget(title)
        title_row.addStretch()
        open_data_btn = QPushButton("打开 data 目录")
        open_data_btn.setObjectName("quiet")
        open_data_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_data_btn.clicked.connect(self._open_data_dir)
        title_row.addWidget(open_data_btn)
        root.addLayout(title_row)

        export_card = self._card()
        ec = QVBoxLayout(export_card)
        ec.setContentsMargins(14, 12, 14, 12)
        ec.setSpacing(8)
        self.trim = QCheckBox("导出 PNG 时裁切透明边")
        self.trim.setChecked(prefs.trim_enabled())
        ec.addWidget(self.trim)
        self.stringhash = QCheckBox("动态提取时读取 StringHash 文件名")
        self.stringhash.setChecked(prefs.stringhash_enabled())
        ec.addWidget(self.stringhash)
        root.addWidget(export_card)

        tools_card = self._card()
        tc = QVBoxLayout(tools_card)
        tc.setContentsMargins(14, 12, 14, 12)
        tc.setSpacing(8)
        lbl_tools = QLabel("外部工具")
        lbl_tools.setObjectName("cardTitle")
        tc.addWidget(lbl_tools)

        self.tool_inputs: dict[str, QLineEdit] = {}
        self.tool_badges: dict[str, QLabel] = {}
        for key, spec in PACKAGES.items():
            row_label = QHBoxLayout()
            name_lbl = QLabel(spec.label)
            name_lbl.setObjectName("muted")
            badge = QLabel()
            badge.setObjectName("badge")
            row_label.addWidget(name_lbl)
            row_label.addStretch()
            row_label.addWidget(badge)
            tc.addLayout(row_label)

            inp_row = QHBoxLayout()
            inp_row.setSpacing(6)
            edit = QLineEdit(prefs.custom_tool(key))
            edit.setPlaceholderText("自动探测")
            edit.textChanged.connect(lambda _, k=key: self._refresh_status(k))
            browse = QPushButton("浏览…")
            browse.setObjectName("secondary")
            browse.setCursor(Qt.CursorShape.PointingHandCursor)
            browse.clicked.connect(lambda _, k=key, s=spec: self._pick_tool(k, s.exe))
            clear = QPushButton("重置")
            clear.setObjectName("quiet")
            clear.setCursor(Qt.CursorShape.PointingHandCursor)
            clear.clicked.connect(lambda _, e=edit: e.clear())
            inp_row.addWidget(edit, 1)
            inp_row.addWidget(browse)
            inp_row.addWidget(clear)
            tc.addLayout(inp_row)
            self.tool_inputs[key] = edit
            self.tool_badges[key] = badge
            self._refresh_status(key)
        root.addWidget(tools_card)

        perf_card = self._card()
        pc = QVBoxLayout(perf_card)
        pc.setContentsMargins(14, 12, 14, 12)
        pc.setSpacing(8)
        w_row = QHBoxLayout()
        w_row.addWidget(QLabel("并行进程数"))
        w_row.addStretch()
        self.work = QSpinBox()
        self.work.setRange(0, 61)
        self.work.setSpecialValueText(f"自动 ({auto_workers()})")
        self.work.setMinimumWidth(130)
        try:
            self.work.setValue(int(prefs.get("parallelism", "0")))
        except ValueError:
            self.work.setValue(0)
        w_row.addWidget(self.work)
        pc.addLayout(w_row)

        t_row = QHBoxLayout()
        t_row.addWidget(QLabel("静态解包超时"))
        t_row.addStretch()
        self.timeout = QSpinBox()
        self.timeout.setRange(10, 3600)
        self.timeout.setSuffix(" 秒")
        self.timeout.setMinimumWidth(130)
        self.timeout.setValue(prefs.timeout())
        t_row.addWidget(self.timeout)
        pc.addLayout(t_row)
        root.addWidget(perf_card)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = QPushButton("取消")
        cancel_btn.setObjectName("secondary")
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("保存")
        save_btn.setObjectName("primary")
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.clicked.connect(self.save)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        root.addLayout(btn_row)

    def _card(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName("card")
        return frame

    def _open_data_dir(self) -> None:
        d = data_root()
        d.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def _pick_tool(self, key: str, exe_name: str) -> None:
        start = str(default_tools_dir()) if default_tools_dir().is_dir() else ""
        chosen = QFileDialog.getOpenFileName(
            self,
            f"选择 {exe_name}",
            start,
            f"可执行文件 ({exe_name});;所有可执行文件 (*.exe)",
        )[0]
        if chosen:
            self.tool_inputs[key].setText(chosen)

    def _refresh_status(self, key: str) -> None:
        custom = self.tool_inputs[key].text().strip()
        resolved = probe_tool(
            key, custom_path=custom or None, extra_dir=self.prefs.tools_dir() or None
        )
        badge = self.tool_badges[key]
        if resolved and resolved.is_file():
            badge.setText("已找到")
            badge.setToolTip(str(resolved))
            badge.setProperty("state", "ok")
        else:
            badge.setText("未找到")
            badge.setToolTip(f"默认查找目录：{default_tools_dir()}")
            badge.setProperty("state", "warn")
        badge.style().unpolish(badge)
        badge.style().polish(badge)

    def save(self) -> None:
        self.prefs.set("parallelism", self.work.value())
        self.prefs.set("timeout", self.timeout.value())
        self.prefs.set("trim", int(self.trim.isChecked()))
        self.prefs.set("stringhash", int(self.stringhash.isChecked()))
        for key, edit in self.tool_inputs.items():
            self.prefs.set(f"tool_{key}", edit.text().strip())
        self.accept()


class AboutDialog(QDialog):
    def __init__(self, prefs: Preferences, parent=None):
        super().__init__(parent)
        self.setWindowTitle("关于 VNForge")
        self.setMinimumWidth(460)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(12)
        emblem = QLabel()
        emblem.setPixmap(icon("layers", "#818CF8", 34).pixmap(34, 34))
        header.addWidget(emblem, 0, Qt.AlignmentFlag.AlignTop)

        head_text = QVBoxLayout()
        head_text.setSpacing(4)
        title_line = QHBoxLayout()
        title_line.setSpacing(8)
        name_lbl = QLabel("VNForge")
        name_lbl.setObjectName("brand")
        ver_badge = QLabel(f"v{__version__}")
        ver_badge.setObjectName("badge")

        has_yua = bool(prefs.resolve_tool("dynamic_kirikiri"))
        has_arc = bool(prefs.resolve_tool("static_cli"))
        if has_yua and has_arc:
            ed_text, ed_state = "Full 完整版", "ok"
        elif has_yua or has_arc:
            ed_text, ed_state = "已加载部分扩展", "ok"
        else:
            ed_text, ed_state = "Pure 纯净版", ""
        ed_badge = QLabel(ed_text)
        ed_badge.setObjectName("badge")
        if ed_state:
            ed_badge.setProperty("state", ed_state)

        title_line.addWidget(name_lbl)
        title_line.addWidget(ver_badge)
        title_line.addWidget(ed_badge)
        title_line.addStretch()
        head_text.addLayout(title_line)

        sub = QLabel("视觉小说立绘解包、部件拼装与事件 CG 差分导出工具")
        sub.setObjectName("muted")
        sub.setWordWrap(True)
        head_text.addWidget(sub)
        header.addLayout(head_text, 1)
        root.addLayout(header)

        info_card = QFrame()
        info_card.setObjectName("card")
        ic = QVBoxLayout(info_card)
        ic.setContentsMargins(14, 12, 14, 12)
        ic.setSpacing(6)

        for key_label, val_text in (
            ("作者", "KaffuAlcaid"),
            ("开源协议", "GNU General Public License v3.0 (GPL-3.0)"),
            (
                "扩展组件",
                f"YuaExtract ({'已就绪' if has_yua else '未安装'}) / arc_unpacker ({'已就绪' if has_arc else '未安装'})",
            ),
            ("上游致谢", "YukiRinne/YuaExtract (AGPL-3.0)、vn-tools/arc_unpacker (GPL-3.0)"),
        ):
            row = QHBoxLayout()
            k_lbl = QLabel(key_label)
            k_lbl.setObjectName("muted")
            k_lbl.setFixedWidth(72)
            v_lbl = QLabel(val_text)
            v_lbl.setWordWrap(True)
            row.addWidget(k_lbl, 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(v_lbl, 1)
            ic.addLayout(row)
        root.addWidget(info_card)

        links_row = QHBoxLayout()
        links_row.setSpacing(8)
        links_row.addWidget(
            btn("GitHub 仓库", lambda: self._open(REPO_URL), "link", "secondary")
        )
        links_row.addWidget(
            btn("扩展组件仓库", lambda: self._open(TOOLS_REPO_URL), "link", "quiet")
        )
        links_row.addWidget(
            btn("版本发布", lambda: self._open(RELEASES_URL), "link", "quiet")
        )
        links_row.addWidget(
            btn("问题反馈", lambda: self._open(ISSUES_URL), "link", "quiet")
        )
        links_row.addStretch()
        root.addLayout(links_row)

        foot_row = QHBoxLayout()
        foot_row.addStretch()
        close_btn = btn("关闭", self.accept, kind="primary")
        foot_row.addWidget(close_btn)
        root.addLayout(foot_row)

    @staticmethod
    def _open(url: str) -> None:
        QDesktopServices.openUrl(QUrl(url))

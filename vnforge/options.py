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

from .intake import Job, auto_workers
from .media import cache_dir, data_root, folder_tag, project_data_dir, unpacked_dir
from .toolkit import PACKAGES, default_tools_dir, probe_tool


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

    def job(self, source, archive: Path | None = None, capture: bool | None = None) -> Job:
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
        elif mode in ("circus", "g00", "bgi", "pna", "artemis"):
            job.mode = mode
            job.containers = source.containers
            if mode == "bgi":
                resolved = self.resolve_tool("static_cli")
                if resolved:
                    job.tool = str(resolved)
        elif mode in ("dynamic", "static"):
            chosen = archive or source.archives[0]
            job.mode = mode
            job.archive = chosen
            job.game = source.games[0] if source.games else None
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

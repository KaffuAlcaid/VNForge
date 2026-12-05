from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import html
from pathlib import Path
import re
import sys
from threading import Event

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QProgressBar,
    QStackedWidget,
    QTabBar,
    QTextEdit,
    QWidget,
)

from .api.v1 import BatchExportRequest, SingleExportRequest
from .discovery import discover
from .export import batch, compose, filename, png, psd
from .intake import run
from .loader import MANAGER
from .media import Cancelled, check
from .options import AboutDialog, Preferences, SettingsDialog
from .plugins.dynamic_kirikiri import HANDOFF_READY, YUA_OPENED
from .portraits import face_preview
from .widgets import (
    DATA,
    ROLE_CHECKED,
    ROLE_HIDE_LABEL,
    ROLE_SUBTITLE,
    STYLE,
    ArtMark,
    Canvas,
    DropCard,
    PosePicker,
    RoleDelegate,
    TileGrid,
    TitleBar,
    WorkshopStyle,
    btn,
    column,
    icon,
    label,
    tool,
)

FACE_GROUP_RE = re.compile(
    r"表情|眉|目|口|嘴|頬|顔|脸|面部|face|eye|mouth|brow|cheek|blush|emo", re.I
)
OUTFIT_GROUP_RE = re.compile(r"服装|身体|造型|服|body|outfit|costume|cloth", re.I)
VIRTUAL_OUTFIT_GROUP = ("__variant_outfit__",)
VIRTUAL_SCALE_GROUP = ("__variant_scale__",)
PREFERRED_OUTFITS = ("私服", "夏私服", "冬私服", "制服", "夏制服", "冬制服")


def rgba(im) -> QImage:
    return QImage(
        im.tobytes(), im.width, im.height, im.width * 4, QImage.Format.Format_RGBA8888
    ).copy()


def opaque_name(s: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-fA-F]{12,64}(?:\.\w+)?", s.strip()))


def group_name(group: tuple[str, ...]) -> str:
    if group == VIRTUAL_OUTFIT_GROUP:
        return "服装"
    if group == VIRTUAL_SCALE_GROUP:
        return "尺寸"
    return "服装" if group == ("身体 / 服装",) else group[-1]


def is_expression_group(group: tuple[str, ...]) -> bool:
    return bool(FACE_GROUP_RE.search(" / ".join(group)))


def is_outfit_group(group: tuple[str, ...]) -> bool:
    return bool(OUTFIT_GROUP_RE.search(" / ".join(group)))


class Bus(QObject):
    log = Signal(str, str)
    progress = Signal(int, int, str)
    ended = Signal(object, object)
    preview = Signal(int, object, object, str)
    portrait = Signal(int, str, object)


class Workshop(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("VNForge")
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1380, screen.width()), min(880, screen.height()))
        self.setMinimumSize(940, 620)
        self.setAcceptDrops(True)

        self.prefs = Preferences()
        self.bus = Bus(self)
        self.bus.log.connect(self.log)
        self.bus.progress.connect(self.progress)
        self.bus.ended.connect(self.finished)
        self.bus.preview.connect(self.receive_preview)
        self.bus.portrait.connect(self.receive_portrait)

        self.pool = ThreadPoolExecutor(1)
        self.preview_pool = ThreadPoolExecutor(3)
        self.stop: Event | None = None
        self.closing = False
        self.job = None
        self.loaded_job = None
        self.loaded_root = None
        self.source = None
        self.origin_path: Path | None = None
        self.asset_mode = "sprite"
        self.action = ""
        self.sheets = []
        self.pose_sheet = None
        self.sheet = None
        self.cur_outfit = ""
        self.cur_scale = ""
        self.last_expr_offset = 0
        self.queue = []
        self.checked: set[int] = set()
        self.by_role: dict[str, list[int]] = {}
        self.titles: dict[str, str] = {}
        self.role_items: dict[str, QListWidgetItem] = {}
        self.tile_items: dict[int, QListWidgetItem] = {}
        self.variant_tiles: dict[str, tuple[object, QListWidgetItem]] = {}
        self.groups: dict[tuple[str, ...], list[int]] = {}
        self.active_group: tuple[str, ...] = ()
        self.generation = 0
        self.epoch = 0
        self.preview_stop = Event()
        self.avatar_stop = Event()
        self.preview_future = None
        self.delay = QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.setInterval(25)
        self.delay.timeout.connect(self.render)
        self.thumb_cache: dict = {}
        self.face_cache: dict = {}
        self.proof_keys: dict = {}
        self.need_fit = True

        self.build()
        QApplication.instance().installEventFilter(self)
        self.shortcut = QShortcut(QKeySequence.StandardKey.Open, self)
        self.shortcut.activated.connect(self.choose_directory)

    def build(self) -> None:
        shell = QWidget()
        shell.setObjectName("shell")
        self.setCentralWidget(shell)
        outer = column(shell, 0, 0)

        top = TitleBar()
        top.setObjectName("top")
        top.setFixedHeight(46)
        head = QHBoxLayout(top)
        head.setContentsMargins(16, 0, 8, 0)
        head.setSpacing(8)
        mark = label("")
        mark.setPixmap(icon("layers", "#818CF8", 22).pixmap(22, 22))
        head.addWidget(mark)
        head.addWidget(label("VNForge", "brand"))
        head.addStretch()

        mode_box = QFrame()
        mode_box.setObjectName("modeSwitch")
        mb = QHBoxLayout(mode_box)
        mb.setContentsMargins(2, 2, 2, 2)
        mb.setSpacing(2)
        self.sprite_mode_btn = btn(
            "立绘", lambda: self.set_asset_mode("sprite"), None, "modeBtn"
        )
        self.cg_mode_btn = btn(
            "CG", lambda: self.set_asset_mode("cg"), None, "modeBtn"
        )
        mb.addWidget(self.sprite_mode_btn)
        mb.addWidget(self.cg_mode_btn)
        head.addWidget(mode_box)
        self._sync_mode_buttons()

        self.open_btn = btn("打开", self.open_menu, "open", "quiet")
        head.addWidget(self.open_btn)
        self.plugin_btn = btn("插件", self.open_plugins, "plugin", "quiet")
        head.addWidget(self.plugin_btn)
        head.addWidget(tool("settings", "设置", self.settings))
        head.addWidget(tool("info", "关于", self.about))
        head.addSpacing(6)
        head.addWidget(tool("minus", "最小化", self.showMinimized))
        head.addWidget(tool("window", "最大化 / 还原", self.maximize_toggle))
        head.addWidget(tool("close", "关闭", self.close, "closeBtn"))
        outer.addWidget(top)

        self.pages = QStackedWidget()
        outer.addWidget(self.pages, 1)

        # Page 1: Drop & Dynamic Extraction
        self.welcome = QWidget()
        self.pages.addWidget(self.welcome)
        wel = column(self.welcome, 24, 12)
        wel.addStretch()

        self.card = DropCard()
        self.card.setObjectName("drop")
        self.card.setMaximumWidth(560)
        self.card.setMinimumWidth(460)
        self.card.setCursor(Qt.CursorShape.PointingHandCursor)
        card = column(self.card, 34, 14)
        card.addWidget(ArtMark(), 0, Qt.AlignmentFlag.AlignHCenter)
        hero = label("拖入游戏目录或封包", "hero")
        hero.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card.addWidget(hero)
        card.addSpacing(4)
        drop_actions = QHBoxLayout()
        drop_actions.setSpacing(10)
        drop_actions.addStretch()
        drop_actions.addWidget(
            btn("选择目录", self.choose_directory, "folder", "primary")
        )
        drop_actions.addWidget(
            btn("选择封包", self.choose_file, "archive", "secondary")
        )
        drop_actions.addStretch()
        card.addLayout(drop_actions)

        self.open_error = label("", "muted")
        self.open_error.setWordWrap(True)
        self.open_error.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.open_error.setStyleSheet("color:#FCA5A5; padding-top:4px;")
        self.open_error.hide()
        card.addWidget(self.open_error)
        self.card.clicked.connect(self.choose_directory)
        wel.addWidget(self.card, 0, Qt.AlignmentFlag.AlignHCenter)

        self.confirm = QFrame()
        self.confirm.setObjectName("confirm")
        self.confirm.setMinimumWidth(460)
        self.confirm.setMaximumWidth(560)
        panel = column(self.confirm, 22, 12)

        title_row = QHBoxLayout()
        self.confirm_title = label("", "section")
        title_row.addWidget(self.confirm_title)
        title_row.addStretch()
        self.tool_badge = label("", "badge")
        title_row.addWidget(self.tool_badge)
        panel.addLayout(title_row)

        self.detected = label("", "muted")
        self.detected.setWordWrap(True)
        panel.addWidget(self.detected)

        self.game_choices = QComboBox()
        panel.addWidget(self.game_choices)

        self.exe_row = QWidget()
        er_layout = QHBoxLayout(self.exe_row)
        er_layout.setContentsMargins(0, 0, 0, 0)
        er_layout.setSpacing(10)
        er_layout.addWidget(label("主程序", "muted"))
        self.exe_choices = QComboBox()
        self.exe_choices.currentIndexChanged.connect(self._sync_dynamic_summary)
        er_layout.addWidget(self.exe_choices, 1)
        panel.addWidget(self.exe_row)

        self.archive_row = QWidget()
        ar_layout = QHBoxLayout(self.archive_row)
        ar_layout.setContentsMargins(0, 0, 0, 0)
        ar_layout.setSpacing(10)
        ar_layout.addWidget(label("目标封包", "muted"))
        self.archive_choices = QComboBox()
        self.archive_choices.currentIndexChanged.connect(self._sync_dynamic_summary)
        ar_layout.addWidget(self.archive_choices, 1)
        panel.addWidget(self.archive_row)

        self.capture = QCheckBox("关联 StringHash 文件名")
        self.capture.setChecked(self.prefs.stringhash_enabled())
        panel.addWidget(self.capture)

        self.confirm_hint = label("", "muted")
        self.confirm_hint.setWordWrap(True)
        self.confirm_hint.hide()
        panel.addWidget(self.confirm_hint)

        self.accept_btn = btn("打开", self.accept_source, "folder", "primary")
        panel.addWidget(self.accept_btn)

        sub_actions = QHBoxLayout()
        sub_actions.setSpacing(8)
        self.takeover_now_btn = btn(
            "立即接管已写出文件", self.end_dynamic, "layers", "secondary"
        )
        self.takeover_now_btn.hide()
        sub_actions.addWidget(self.takeover_now_btn)
        self.existing_dir_btn = btn(
            "打开已有目录…", self.choose_directory, "folder", "quiet"
        )
        sub_actions.addWidget(self.existing_dir_btn)
        sub_actions.addStretch()
        self.back = btn(
            "返回",
            lambda: self.pages.setCurrentWidget(self.studio),
            kind="quiet",
        )
        sub_actions.addWidget(self.back)
        panel.addLayout(sub_actions)

        self.confirm.hide()
        wel.addWidget(self.confirm, 0, Qt.AlignmentFlag.AlignHCenter)
        wel.addStretch()

        # Page 2: Three-Column Studio
        self.studio = QWidget()
        self.pages.addWidget(self.studio)
        studio = QHBoxLayout(self.studio)
        studio.setContentsMargins(0, 0, 0, 0)
        studio.setSpacing(0)

        left = QFrame()
        left.setObjectName("side")
        left.setFixedWidth(240)
        lb = column(left, 14, 10)
        lr = QHBoxLayout()
        self.role_header = label("角色", "section")
        lr.addWidget(self.role_header)
        lr.addStretch()
        self.count = label("0", "badge")
        lr.addWidget(self.count)
        lb.addLayout(lr)

        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索角色…")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(self.filter_roles)
        lb.addWidget(self.search)

        self.roles = QListWidget()
        self.roles.setObjectName("roles")
        self.roles.setItemDelegate(RoleDelegate(self.roles))
        self.roles.setMouseTracking(True)
        self.roles.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.roles.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.roles.setSpacing(4)
        self.roles.currentItemChanged.connect(self.role_changed)
        lb.addWidget(self.roles, 1)

        lb.addWidget(label("姿态", "muted"))
        self.poses = PosePicker()
        self.poses.currentIndexChanged.connect(self.pose_changed)
        lb.addWidget(self.poses)
        studio.addWidget(left)

        self.canvas = Canvas()
        studio.addWidget(self.canvas, 1)

        right = QFrame()
        right.setObjectName("side")
        right.setFixedWidth(336)
        rb = column(right, 14, 10)

        rr = QHBoxLayout()
        rr.addWidget(label("部件", "section"))
        rr.addStretch()
        self.parts_count = label("", "muted")
        rr.addWidget(self.parts_count)
        rb.addLayout(rr)

        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.tabs.setDrawBase(False)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.currentChanged.connect(self.group_changed)
        rb.addWidget(self.tabs)

        self.grid = TileGrid()
        self.grid.itemClicked.connect(self.toggle_tile)
        rb.addWidget(self.grid, 1)

        self.tile_shortcuts = [
            QShortcut(
                QKeySequence(k), self.grid, context=Qt.ShortcutContext.WidgetShortcut
            )
            for k in ("Space", "Return")
        ]
        for sc in self.tile_shortcuts:
            sc.activated.connect(
                lambda: (
                    self.toggle_tile(self.grid.currentItem())
                    if self.grid.currentItem()
                    else None
                )
            )

        export_row = QHBoxLayout()
        export_row.setSpacing(8)
        self.png_btn = btn(
            "导出 PNG", lambda: self.save_one(False), "export", "primary"
        )
        self.psd_btn = btn(
            "分层 PSD", lambda: self.save_one(True), "stack", "secondary"
        )
        export_row.addWidget(self.png_btn, 3)
        export_row.addWidget(self.psd_btn, 2)
        self.ext_export_btn = btn("扩展", self.open_ext_export_menu, "plugin", "secondary")
        export_row.addWidget(self.ext_export_btn)
        rb.addLayout(export_row)

        q_row = QHBoxLayout()
        q_row.setSpacing(5)
        self.queue_btn = btn("队列 (0)", self.show_queue, "queue", "quiet")
        q_row.addWidget(self.queue_btn, 1)
        self.add_cur_btn = btn("+当前", lambda: self.add_queue(False), None, "compactQuiet")
        self.add_cur_btn.setToolTip("将当前画面组合加入队列")
        self.add_grp_btn = btn("+整组", lambda: self.add_queue(True), None, "compactQuiet")
        self.add_grp_btn.setToolTip("将当前标签页的所有差分加入队列")
        self.add_role_btn = btn("+角色", self.add_character_queue, None, "compactQuiet")
        self.add_role_btn.setToolTip("将该角色所有姿态的立绘批量加入队列")
        for b in (self.add_cur_btn, self.add_grp_btn, self.add_role_btn):
            q_row.addWidget(b)
        rb.addLayout(q_row)
        studio.addWidget(right)

        self.logs = QTextEdit()
        self.logs.setObjectName("logDrawer")
        self.logs.setReadOnly(True)
        self.logs.setMaximumHeight(132)
        self.logs.document().setMaximumBlockCount(500)
        self.logs.setAcceptDrops(False)
        self.logs.viewport().setAcceptDrops(False)
        self.logs.hide()
        outer.addWidget(self.logs)

        st = QFrame()
        st.setObjectName("status")
        st.setFixedHeight(28)
        sl = QHBoxLayout(st)
        sl.setContentsMargins(14, 0, 10, 0)
        sl.setSpacing(8)
        self.dot = label("●")
        self.dot.setStyleSheet("color:#6366F1; font-size:9px;")
        sl.addWidget(self.dot)
        self.status = label("就绪", "muted")
        sl.addWidget(self.status, 1)

        self.meter = QProgressBar()
        self.meter.setFixedSize(124, 4)
        self.meter.setTextVisible(False)
        self.meter.hide()
        sl.addWidget(self.meter)

        self.handoff = btn("完成接管", self.end_dynamic, None, "statusAccent")
        self.handoff.hide()
        sl.addWidget(self.handoff)

        self.cancel_btn = btn("取消", self.cancel, None, "statusBtn")
        self.cancel_btn.hide()
        sl.addWidget(self.cancel_btn)

        self.log_btn = btn("日志", self.toggle_log, "log", "statusBtn")
        sl.addWidget(self.log_btn)
        outer.addWidget(st)

        self.set_buttons()

    def maximize_toggle(self) -> None:
        self.showNormal() if self.isMaximized() else self.showMaximized()

    def eventFilter(self, obj, event) -> bool:
        if (
            event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
            and isinstance(obj, QWidget)
            and obj.window() is self
            and not self.isMaximized()
        ):
            pos = self.mapFromGlobal(event.globalPosition().toPoint())
            edge = Qt.Edge(0)
            if pos.x() < 5:
                edge |= Qt.Edge.LeftEdge
            elif pos.x() > self.width() - 6:
                edge |= Qt.Edge.RightEdge
            if pos.y() < 5:
                edge |= Qt.Edge.TopEdge
            elif pos.y() > self.height() - 6:
                edge |= Qt.Edge.BottomEdge
            if edge and self.windowHandle() and self.windowHandle().startSystemResize(edge):
                return True
        return super().eventFilter(obj, event)

    def settings(self) -> None:
        if SettingsDialog(self.prefs, self).exec():
            if not self.stop and self.confirm.isVisible() and self.source and self.source.kind == "dynamic":
                self.found(self.source)

    def about(self) -> None:
        AboutDialog(self.prefs, self).exec()

    def open_plugins(self) -> None:
        from .plugin_ui import PluginCenterDialog

        PluginCenterDialog(self.prefs, self).exec()
        self._refresh_exporter_button()
        if not self.stop and self.confirm.isVisible() and self.source and self.source.kind == "dynamic" and self.origin_path:
            self.open_path(self.origin_path)

    def _refresh_exporter_button(self) -> None:
        exporters = MANAGER.active_exporters()
        self.ext_export_btn.setVisible(bool(exporters))
        self.ext_export_btn.setEnabled(self.stop is None and (
            self.sheet is not None or bool(self.queue) and any(e.supports_batch for _, e in exporters)
        ))

    def _refresh_dynamic_tool_badge(self) -> None:
        exe = self.prefs.resolve_tool("dynamic_kirikiri")
        if exe and exe.is_file():
            self.tool_badge.setText("YuaExtract 已就绪")
            self.tool_badge.setProperty("state", "ok")
            self.tool_badge.setToolTip(str(exe))
        else:
            self.tool_badge.setText("缺少 YuaExtract")
            self.tool_badge.setProperty("state", "warn")
            self.tool_badge.setToolTip("请在设置中指定 YuaExtract.exe 路径")
        self.tool_badge.style().unpolish(self.tool_badge)
        self.tool_badge.style().polish(self.tool_badge)

    def open_menu(self) -> None:
        m = QMenu(self)
        m.addAction("打开目录…", self.choose_directory)
        m.addAction("打开封包…", self.choose_file)
        if (
            self.sheets
            and self.loaded_job
            and self.loaded_job.mode
            not in (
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
                "ext_decoder",
            )
        ):
            m.addSeparator()
            m.addAction("刷新名称映射", self.refresh_names)
        if self.sheets:
            m.addSeparator()
            m.addAction("返回首页", self._show_welcome_drop)
        m.exec(self.open_btn.mapToGlobal(self.open_btn.rect().bottomLeft()))

    def _show_welcome_drop(self) -> None:
        self.confirm.hide()
        self.open_error.hide()
        self.card.show()
        self.pages.setCurrentWidget(self.welcome)

    def choose_directory(self) -> None:
        if self.stop:
            return
        path = QFileDialog.getExistingDirectory(self, "选择游戏目录或图层目录")
        if path:
            self.open_path(path)

    def refresh_names(self) -> None:
        old = self.loaded_job
        if not old:
            return
        job = replace(old, mode="directory", maps=list(old.maps))
        self.start(
            "更新名称映射",
            lambda stop: run(job, stop, self.bus.log.emit, self.bus.progress.emit),
        )

    def choose_file(self) -> None:
        if self.stop:
            return
        path = QFileDialog.getOpenFileName(self, "选择封包文件", "", "所有文件 (*)")[0]
        if path:
            self.open_path(path)

    def _sync_mode_buttons(self) -> None:
        for b, key in ((self.sprite_mode_btn, "sprite"), (self.cg_mode_btn, "cg")):
            b.setProperty("active", self.asset_mode == key)
            b.style().unpolish(b)
            b.style().polish(b)
        if hasattr(self, "role_header"):
            self.role_header.setText("分组" if self.asset_mode == "cg" else "角色")

    def set_asset_mode(self, mode: str) -> None:
        if mode == self.asset_mode or self.stop is not None:
            return
        self.asset_mode = mode
        self._sync_mode_buttons()
        if self.origin_path and self.origin_path.exists():
            self.open_path(self.origin_path)

    def open_path(self, path: str | Path) -> None:
        if self.stop:
            return
        self.origin_path = Path(path).resolve()
        mode = self.asset_mode
        self.confirm.hide()
        self.card.show()
        self.open_error.hide()
        self.start("识别资源", lambda stop: discover(path, stop, mode))

    def dragEnterEvent(self, e) -> None:
        urls = e.mimeData().urls()
        if not self.stop and len(urls) == 1 and urls[0].isLocalFile():
            self.highlight(True)
            e.acceptProposedAction()

    def dragLeaveEvent(self, e) -> None:
        self.highlight(False)
        e.accept()

    def highlight(self, on: bool) -> None:
        self.card.setProperty("over", on)
        self.card.style().unpolish(self.card)
        self.card.style().polish(self.card)

    def dropEvent(self, e) -> None:
        self.highlight(False)
        urls = e.mimeData().urls()
        if not self.stop and len(urls) == 1 and urls[0].isLocalFile():
            self.open_path(urls[0].toLocalFile())
            e.acceptProposedAction()

    def found(self, source) -> None:
        self.source = source
        self.accept_btn.show()
        if source.kind in (
            "directory",
            "image",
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
            "static",
            "ext_decoder",
            "ext_archive",
        ):
            self.import_job(self.prefs.job(source))
            return

        self.pages.setCurrentWidget(self.welcome)
        self.card.hide()
        self.confirm.show()
        self.confirm_hint.hide()
        self.takeover_now_btn.hide()
        self.back.setVisible(bool(self.sheets))

        is_library = source.kind == "library"
        is_dynamic = source.kind == "dynamic"
        self.game_choices.setVisible(is_library)
        self.game_choices.clear()
        self.exe_row.setVisible(is_dynamic and len(source.games) > 1)
        self.exe_choices.blockSignals(True)
        self.exe_choices.clear()
        self.exe_choices.blockSignals(False)
        self.archive_row.setVisible(is_dynamic and len(source.archives) > 1)
        self.archive_choices.blockSignals(True)
        self.archive_choices.clear()
        self.archive_choices.blockSignals(False)
        self.capture.setVisible(is_dynamic)
        self.existing_dir_btn.setVisible(is_dynamic)
        self.tool_badge.setVisible(is_dynamic)

        if is_library:
            for item in source.choices:
                self.game_choices.addItem(item.path.name)
            self.confirm_title.setText("选择游戏")
            self.detected.setText("当前目录下有多个游戏：")
            self.accept_btn.setText("打开")
            self.accept_btn.setIcon(icon("folder", "#FFFFFF"))
            self.status.setText("请选择游戏")
        else:
            title = (
                source.selected_name
                or (source.path.stem if source.path.is_file() else source.path.name)
            )
            self.confirm_title.setText(title)
            self.exe_choices.blockSignals(True)
            for g in source.games:
                self.exe_choices.addItem(g.name, g)
            self.exe_choices.blockSignals(False)
            self.archive_choices.blockSignals(True)
            for arc in source.archives:
                self.archive_choices.addItem(arc.name, arc)
            self.archive_choices.blockSignals(False)
            self._sync_dynamic_summary()
            self._refresh_dynamic_tool_badge()
            self.capture.setChecked(self.prefs.stringhash_enabled())
            self.accept_btn.setText("打开 YuaExtract 手动提取")
            self.accept_btn.setIcon(icon("bolt", "#FFFFFF"))

    def _sync_dynamic_summary(self, _index: int = -1) -> None:
        if not self.source or self.source.kind != "dynamic":
            return
        cur_exe = self.exe_choices.currentData() or (
            self.source.games[0] if self.source.games else None
        )
        cur_arc = self.archive_choices.currentData() or (
            self.source.archives[0] if self.source.archives else None
        )
        exe_name = cur_exe.name if cur_exe else "未找到 32 位主程序"
        target_arc = cur_arc.name if cur_arc else ""
        self.detected.setText(f"主程序：{exe_name}\n立绘包：{target_arc}")
        self.status.setText(f"待提取：{target_arc}")

    def accept_source(self) -> None:
        if self.stop or not self.source:
            return
        if self.source.kind == "library":
            choice = self.source.choices[self.game_choices.currentIndex()]
            self.origin_path = choice.path
            self.found(choice)
            return
        self.start_source_job()

    def start_source_job(self) -> None:
        try:
            chosen_game = (
                self.exe_choices.currentData()
                if self.exe_row.isVisible() and self.exe_choices.currentData()
                else None
            )
            chosen_arc = (
                self.archive_choices.currentData()
                if self.archive_row.isVisible() and self.archive_choices.currentData()
                else None
            )
            self.prefs.set("stringhash", int(self.capture.isChecked()))
            self.import_job(
                self.prefs.job(
                    self.source,
                    archive=chosen_arc,
                    capture=self.capture.isChecked(),
                    game=chosen_game,
                )
            )
        except (ValueError, OSError) as e:
            self.import_error(str(e))

    def import_error(self, message: str) -> None:
        self.message(message, "error")
        self.pages.setCurrentWidget(self.welcome)
        if self.confirm.isVisible():
            self.confirm_hint.setText(message)
            self.confirm_hint.setStyleSheet("color:#FCA5A5;")
            self.confirm_hint.show()
        else:
            self.card.show()
            self.open_error.setText(message)
            self.open_error.show()

    def import_job(self, job) -> None:
        self.job = job
        is_dyn = job.mode == "dynamic" and job.adapter in ("", "dynamic_kirikiri")
        self.handoff.setVisible(is_dyn)
        self.handoff.setEnabled(False)
        self.takeover_now_btn.setVisible(is_dyn)
        self.takeover_now_btn.setEnabled(False)
        if is_dyn:
            self.confirm_hint.setStyleSheet("")
            self.confirm_hint.setText("正在启动 YuaExtract…")
            self.confirm_hint.show()
        self.start(
            "导入图层",
            lambda stop: run(job, stop, self.bus.log.emit, self.bus.progress.emit),
        )

    def end_dynamic(self) -> None:
        if self.job:
            self.job.finished.set()
            self.handoff.setEnabled(False)
            self.takeover_now_btn.setEnabled(False)

    def set_buttons(self) -> None:
        busy = self.stop is not None
        self.open_btn.setEnabled(not busy)
        self.plugin_btn.setEnabled(not busy)
        self._refresh_exporter_button()
        self.sprite_mode_btn.setEnabled(not busy)
        self.cg_mode_btn.setEnabled(not busy)
        self.accept_btn.setEnabled(not busy)
        self.existing_dir_btn.setEnabled(not busy)
        self.exe_choices.setEnabled(not busy)
        self.archive_choices.setEnabled(not busy)
        self.capture.setEnabled(not busy)
        self.cancel_btn.setVisible(busy)
        self.cancel_btn.setEnabled(busy)
        has_sheet = not busy and self.sheet is not None
        for w in (
            self.png_btn,
            self.psd_btn,
            self.add_cur_btn,
            self.add_grp_btn,
            self.add_role_btn,
        ):
            w.setEnabled(has_sheet)
        self.queue_btn.setEnabled(not busy and bool(self.queue))
        self.queue_btn.setText(f"队列 ({len(self.queue)})")

    def toggle_log(self) -> None:
        visible = not self.logs.isVisible()
        self.logs.setVisible(visible)
        self.log_btn.setText("收起日志" if visible else "日志")

    def log(self, level: str, text: str) -> None:
        color = {
            "error": "#FCA5A5",
            "warn": "#FCD34D",
            "success": "#A5B4FC",
        }.get(level, "#B0B5C8")
        self.logs.append(f'<span style="color:{color}">{html.escape(text)}</span>')

    def message(self, text: str, level: str = "info") -> None:
        self.status.setText(text.splitlines()[0])
        self.status.setToolTip(text)
        dot_color = {
            "error": "#EF4444",
            "warn": "#F59E0B",
            "success": "#6366F1",
        }.get(level, "#6366F1")
        self.dot.setStyleSheet(f"color:{dot_color}; font-size:9px;")
        self.log(level, text)

    def progress(self, n: int, total: int, text: str) -> None:
        self.status.setText(text if not total else f"{text} ({n}/{total})")
        if text.startswith(YUA_OPENED) and self.job and self.job.mode == "dynamic":
            self.confirm_hint.setText(
                f"{text}\n① 点击「步骤1」启动游戏后，将所需 .xp3（若立绘拆分为 char.xp3 + parts.xp3 等多包可一并拖入）拖入弹出的解包小窗；"
                "② 如需还原文件名可继续步骤 2、3；③ 全部完成后关闭 YuaExtract 或点击下方「立即接管已写出文件」进入工作台。"
                "（若汉化主程序注入失败，请取消后在主程序下拉框切换原版 EXE）"
            )
        if text.startswith(HANDOFF_READY) and self.job and self.job.mode == "dynamic":
            self.handoff.setEnabled(True)
            self.takeover_now_btn.setEnabled(True)
            self.confirm_hint.setText(text)
            self.confirm_hint.show()
        self.meter.show()
        self.meter.setRange(0, total)
        self.meter.setValue(n)
        if text.startswith(("正在嗅探", "检查解码", "正在并行")):
            self.handoff.hide()
            self.takeover_now_btn.hide()

    def start(self, action: str, fn) -> None:
        if self.stop is not None:
            return
        self.action = action
        self.stop = Event()
        stop = self.stop
        self.set_buttons()
        self.progress(0, 0, action)

        def work():
            try:
                self.bus.ended.emit(fn(stop), None)
            except Exception as e:
                self.bus.ended.emit(None, e)

        self.pool.submit(work)

    def cancel(self) -> None:
        if self.stop:
            self.stop.set()
            self.cancel_btn.setEnabled(False)
            self.status.setText("正在取消…")

    def finished(self, result, error) -> None:
        action = self.action
        self.stop = None
        self.meter.hide()
        self.handoff.hide()
        self.takeover_now_btn.hide()
        self.set_buttons()
        if self.closing:
            QTimer.singleShot(0, self.close)
            return
        if isinstance(error, Cancelled):
            self.message("已取消", "warn")
            return
        if error:
            if action in ("导入图层", "识别资源"):
                self.import_error(str(error))
            else:
                self.message(str(error), "error")
            return
        if action == "识别资源":
            try:
                self.found(result)
            except Exception as e:
                self.import_error(str(e))
        elif action == "导入图层":
            self.loaded_job = self.job
            self.loaded_root = self.source.path if self.source else self.job.root
            self.populate(result)
            total_canvases = sum(
                len(s.variants) if getattr(s, "variants", ()) else 1 for s in result
            )
            if total_canvases > len(result):
                self.message(
                    f"已加载 {len(self.by_role)} 个角色，{len(result)} 个姿态（共 {total_canvases} 个画布）",
                    "success",
                )
            else:
                self.message(
                    f"已加载 {len(self.by_role)} 个角色，共 {len(result)} 个画布",
                    "success",
                )
        elif action == "更新名称映射":
            source = self.sheet.source if self.sheet else None
            selected = (
                {self.sheet.layers[i].asset.source for i in self.checked}
                if self.sheet
                else set()
            )
            self.populate(result)
            for n, s in enumerate(result):
                if s.source == source and s.character in self.role_items:
                    self.roles.setCurrentItem(self.role_items[s.character])
                    self.poses.setCurrentIndex(self.by_role[s.character].index(n))
                    matched = {
                        i for i, l in enumerate(s.layers) if l.asset.source in selected
                    }
                    if matched or not selected:
                        self.checked = matched
                        self.group_changed(self.tabs.currentIndex())
                    break
            self.message("名称映射已更新", "success")
        else:
            self.message(f"已导出至 {result}", "success")

    def populate(self, sheets) -> None:
        self.avatar_stop.set()
        self.avatar_stop = Event()
        self.epoch += 1
        epoch = self.epoch
        self.sheets = sheets
        self.pose_sheet = None
        self.sheet = None
        self.cur_outfit = ""
        self.cur_scale = ""
        self.by_role = defaultdict(list)
        self.titles = {}
        self.role_items = {}
        for i, s in enumerate(sheets):
            self.by_role[s.character].append(i)

        self.search.clear()
        self.roles.blockSignals(True)
        self.roles.clear()
        self.poses.clear()
        self.thumb_cache.clear()
        self.face_cache.clear()

        libraries = sorted(
            self.by_role.items(),
            key=lambda kv: (
                opaque_name(kv[0].replace("\\", "/").rsplit("/", 1)[-1]),
                -len(kv[1])
                if opaque_name(kv[0].replace("\\", "/").rsplit("/", 1)[-1])
                else 0,
                kv[0].casefold(),
            ),
        )
        for n, (key, ids) in enumerate(libraries, 1):
            last = key.replace("\\", "/").rsplit("/", 1)[-1]
            is_hash = opaque_name(last)
            title = f"角色 {n:02d}" if is_hash else last
            self.titles[key] = title
            it = QListWidgetItem(icon("layers", "#7D829A", 36), title)
            it.setSizeHint(QSize(200, 60))
            it.setData(DATA, key)
            it.setData(ROLE_SUBTITLE, f"{len(ids)} 个姿态")
            it.setToolTip(f"{title}\n路径：{key}\n共 {len(ids)} 个姿态")
            self.roles.addItem(it)
            self.role_items[key] = it

        self.count.setText(str(len(self.by_role)))
        self.roles.blockSignals(False)
        self.confirm.hide()
        self.pages.setCurrentWidget(self.studio)
        if self.roles.count():
            self.roles.setCurrentRow(0)
        self.set_buttons()

        stop = self.avatar_stop
        representatives = [(key, sheets[ids[0]]) for key, ids in libraries]

        def avatars():
            from PIL import Image

            for key, s in representatives:
                try:
                    check(stop)
                    ids = s.defaults()
                    face = next(
                        (i for i in ids if is_expression_group(s.layers[i].group)),
                        None,
                    )
                    if face is not None:
                        im = face_preview(
                            s, face, [i for i in ids if i != face], stop, {}
                        )
                    else:
                        with s.layers[ids[0]].asset.open_thumb() as thumb:
                            im = thumb.crop(
                                (0, 0, thumb.width, min(thumb.height, thumb.width))
                            )
                    im.thumbnail((96, 96), Image.Resampling.LANCZOS)
                    check(stop)
                    self.bus.portrait.emit(epoch, key, rgba(im))
                except Cancelled:
                    return
                except Exception:
                    continue

        self.preview_pool.submit(avatars)

    def receive_portrait(self, epoch: int, key: str, image: QImage) -> None:
        if epoch == self.epoch and key in self.role_items:
            self.role_items[key].setIcon(QIcon(QPixmap.fromImage(image)))

    def pose_title(self, s, index: int) -> str:
        return (
            (f"姿态 {index + 1:02d}" if len(s.layers) > 1 else f"单图 {index + 1:02d}")
            if opaque_name(s.name)
            else s.name
        )

    def filter_roles(self, text: str) -> None:
        needle = text.strip().casefold()
        first = None
        for key, it in self.role_items.items():
            matches = any(
                needle
                in (
                    self.sheets[k].name
                    + " "
                    + self.pose_title(self.sheets[k], n)
                    + " "
                    + " ".join(v.outfit for v in getattr(self.sheets[k], "variants", ()))
                ).casefold()
                for n, k in enumerate(self.by_role[key])
            )
            visible = (
                not needle
                or needle in (key + " " + self.titles[key]).casefold()
                or matches
            )
            it.setHidden(not visible)
            if visible and first is None:
                first = it
        if first and (
            not self.roles.currentItem() or self.roles.currentItem().isHidden()
        ):
            self.roles.setCurrentItem(first)

    def role_changed(self, item, old=None) -> None:
        if not item:
            return
        ids = self.by_role[item.data(DATA)]
        self.poses.blockSignals(True)
        self.poses.clear()
        for n, i in enumerate(ids):
            self.poses.addItem(self.pose_title(self.sheets[i], n), i)
            self.poses.setItemData(n, self.sheets[i].name, Qt.ItemDataRole.ToolTipRole)
        self.poses.blockSignals(False)
        self.poses.setCurrentIndex(0)
        self.pose_changed(0)

    def _resolve_variant(self, pose_s, outfit: str, scale: str):
        variants = pose_s.variants
        for v in variants:
            if v.outfit == outfit and v.scale == scale:
                return v
        for v in variants:
            if v.outfit == outfit:
                return v
        for v in variants:
            if v.scale == scale:
                return v
        return variants[0]

    def _default_variant(self, pose_s):
        outfits = list(dict.fromkeys(v.outfit for v in pose_s.variants))
        pref_out = next((o for o in PREFERRED_OUTFITS if o in outfits), outfits[0])
        cands = [v for v in pose_s.variants if v.outfit == pref_out]
        return next(
            (v for v in cands if v.scale == "标准"),
            next((v for v in cands if v.scale == "L"), cands[0]),
        )

    @staticmethod
    def _vthumb_key(vs) -> Path:
        if vs.source is not None:
            return vs.source.parent / f"__vthumb__{vs.source.name}"
        return Path(f"__vthumb__{id(vs)}")

    def _sync_sheet_tabs(self, preferred_group: tuple[str, ...] | None = None) -> None:
        grouped = defaultdict(list)
        for i, l in enumerate(self.sheet.layers):
            grouped[l.group].append(i)
        self.groups = dict(grouped)

        tab_groups: list[tuple[str, ...]] = []
        has_variants = bool(self.pose_sheet and getattr(self.pose_sheet, "variants", ()))
        if has_variants:
            outfits = list(dict.fromkeys(v.outfit for v in self.pose_sheet.variants))
            scales = list(dict.fromkeys(v.scale for v in self.pose_sheet.variants))
            if len(outfits) > 1 or (outfits and outfits[0] != "默认"):
                tab_groups.append(VIRTUAL_OUTFIT_GROUP)
            if len(scales) > 1:
                tab_groups.append(VIRTUAL_SCALE_GROUP)
            for g in self.groups:
                if g == ("底图",):
                    continue
                tab_groups.append(g)
        else:
            tab_groups = list(self.groups.keys())

        self.tabs.blockSignals(True)
        while self.tabs.count():
            self.tabs.removeTab(0)
        chosen = 0
        found_expr = False
        for n, group in enumerate(tab_groups):
            self.tabs.addTab(group_name(group))
            self.tabs.setTabData(n, group)
            self.tabs.setTabToolTip(n, group_name(group) if group in (VIRTUAL_OUTFIT_GROUP, VIRTUAL_SCALE_GROUP) else " / ".join(group))
            if preferred_group is None and not found_expr and is_expression_group(group):
                chosen = n
                found_expr = True
        if preferred_group is not None and preferred_group in tab_groups:
            chosen = tab_groups.index(preferred_group)
        if self.tabs.count():
            self.tabs.setCurrentIndex(chosen)
        self.tabs.blockSignals(False)

        if has_variants:
            n_out = len(dict.fromkeys(v.outfit for v in self.pose_sheet.variants))
            expr_cnt = sum(len(ids) for g, ids in self.groups.items() if is_expression_group(g))
            self.parts_count.setText(
                f"{n_out} 服装 / {expr_cnt} 表情" if expr_cnt else f"{n_out} 套服装"
            )
        else:
            self.parts_count.setText(f"{len(self.sheet.layers)} 个部件")

        self.group_changed(chosen if self.tabs.count() else -1)

    def _switch_variant(self, new_outfit: str, new_scale: str) -> None:
        if not self.pose_sheet or not self.pose_sheet.variants:
            return
        old_expr_ids = [
            i for i, l in enumerate(self.sheet.layers) if is_expression_group(l.group)
        ]
        selected_expr = [i for i in old_expr_ids if i in self.checked]
        expr_enabled = True
        if old_expr_ids:
            if selected_expr:
                self.last_expr_offset = old_expr_ids.index(selected_expr[0])
            else:
                expr_enabled = False

        vent = self._resolve_variant(self.pose_sheet, new_outfit, new_scale)
        self.cur_outfit = vent.outfit
        self.cur_scale = vent.scale
        self.sheet = vent.sheet

        base_checked = {
            i
            for i in self.sheet.defaults()
            if not is_expression_group(self.sheet.layers[i].group)
        }
        new_expr_ids = [
            i for i, l in enumerate(self.sheet.layers) if is_expression_group(l.group)
        ]
        if new_expr_ids and expr_enabled:
            pick = (
                new_expr_ids[self.last_expr_offset]
                if self.last_expr_offset < len(new_expr_ids)
                else new_expr_ids[0]
            )
            base_checked.add(pick)
        self.checked = base_checked
        self.face_cache = {}
        self.need_fit = True
        self._sync_sheet_tabs(preferred_group=self.active_group)
        self.set_buttons()

    def pose_changed(self, index: int) -> None:
        if index < 0 or self.poses.currentData() is None:
            return
        self.pose_sheet = self.sheets[self.poses.currentData()]
        self.last_expr_offset = 0
        if getattr(self.pose_sheet, "variants", ()):
            vent = self._default_variant(self.pose_sheet)
            self.cur_outfit = vent.outfit
            self.cur_scale = vent.scale
            self.sheet = vent.sheet
        else:
            self.cur_outfit = ""
            self.cur_scale = ""
            self.sheet = self.pose_sheet
        self.checked = set(self.sheet.defaults())
        self.face_cache = {}
        self.need_fit = True
        self._sync_sheet_tabs(preferred_group=None)
        self.set_buttons()

    def group_changed(self, index: int) -> None:
        self.grid.clear()
        self.tile_items = {}
        self.variant_tiles = {}
        if index < 0 or not self.sheet:
            return
        self.active_group = tuple(self.tabs.tabData(index))

        if self.active_group == VIRTUAL_OUTFIT_GROUP and self.pose_sheet:
            self.grid.configure_mode(expression_mode=False, hide_labels=False)
            outfits = list(dict.fromkeys(v.outfit for v in self.pose_sheet.variants))
            for out_name in outfits:
                vent = self._resolve_variant(self.pose_sheet, out_name, self.cur_scale)
                item = QListWidgetItem(out_name)
                item.setData(DATA, ("outfit", out_name))
                item.setData(ROLE_CHECKED, out_name == self.cur_outfit)
                item.setData(ROLE_HIDE_LABEL, False)
                expr_n = sum(1 for l in vent.sheet.layers if is_expression_group(l.group))
                item.setToolTip(
                    f"服装：{out_name}\n尺寸：{vent.scale}（{vent.sheet.size[0]}×{vent.sheet.size[1]}）\n表情：{expr_n} 项"
                )
                tkey = self._vthumb_key(vent.sheet)
                if tkey in self.thumb_cache:
                    item.setIcon(self.thumb_cache[tkey])
                self.grid.addItem(item)
                self.variant_tiles[out_name] = (vent, item)
            self.schedule()
            return

        if self.active_group == VIRTUAL_SCALE_GROUP and self.pose_sheet:
            self.grid.configure_mode(expression_mode=False, hide_labels=False)
            scale_entries = [
                v for v in self.pose_sheet.variants if v.outfit == self.cur_outfit
            ]
            if not scale_entries:
                seen_sc = set()
                for v in self.pose_sheet.variants:
                    if v.scale not in seen_sc:
                        seen_sc.add(v.scale)
                        scale_entries.append(v)
            for vent in scale_entries:
                w, h = vent.sheet.size
                lbl = f"{vent.scale} ({w}×{h})"
                item = QListWidgetItem(lbl)
                item.setData(DATA, ("scale", vent.scale))
                item.setData(ROLE_CHECKED, vent.scale == self.cur_scale)
                item.setData(ROLE_HIDE_LABEL, False)
                item.setToolTip(f"尺寸档位：{vent.scale}\n当前服装：{vent.outfit}\n画布分辨率：{w}×{h}")
                tkey = self._vthumb_key(vent.sheet)
                if tkey in self.thumb_cache:
                    item.setIcon(self.thumb_cache[tkey])
                self.grid.addItem(item)
                self.variant_tiles[vent.scale] = (vent, item)
            self.schedule()
            return

        ids = self.groups[self.active_group]
        expr_mode = is_expression_group(self.active_group)
        all_hashed = all(opaque_name(self.sheet.layers[i].name) for i in ids)
        self.grid.configure_mode(expression_mode=expr_mode, hide_labels=all_hashed)

        for i in ids:
            l = self.sheet.layers[i]
            is_hash = opaque_name(l.name)
            display_title = "" if is_hash else l.name
            item = QListWidgetItem(display_title)
            item.setData(DATA, i)
            item.setData(ROLE_CHECKED, i in self.checked)
            item.setData(ROLE_HIDE_LABEL, is_hash)
            tip_lines = [
                l.name if not is_hash else f"哈希：{l.name}",
                f"文件：{l.asset.source.name}",
                f"位置：({l.x}, {l.y})  尺寸：{l.asset.size[0]}×{l.asset.size[1]}  匹配：{l.match}",
            ]
            item.setToolTip("\n".join(tip_lines))
            if not expr_mode and l.asset.thumb in self.thumb_cache:
                item.setIcon(self.thumb_cache[l.asset.thumb])
            self.grid.addItem(item)
            self.tile_items[i] = item

        self.schedule()

    def selected(self) -> tuple[int, ...]:
        return tuple(sorted(self.checked))

    def toggle_tile(self, it: QListWidgetItem | None) -> None:
        if it is None:
            return
        raw = it.data(DATA)
        if isinstance(raw, tuple) and len(raw) == 2 and raw[0] in ("outfit", "scale"):
            kind, val = raw
            target_out = val if kind == "outfit" else self.cur_outfit
            target_sc = val if kind == "scale" else self.cur_scale
            if (target_out, target_sc) != (self.cur_outfit, self.cur_scale):
                self._switch_variant(target_out, target_sc)
            return

        i = raw
        if i in self.checked:
            self.checked.remove(i)
        else:
            if not (
                QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier
            ):
                self.checked.difference_update(self.groups[self.active_group])
            self.checked.add(i)
            if is_expression_group(self.active_group):
                self.last_expr_offset = self.groups[self.active_group].index(i)
        for j, item in self.tile_items.items():
            item.setData(ROLE_CHECKED, j in self.checked)
        self.grid.viewport().update()
        self.schedule()

    def schedule(self) -> None:
        self.generation += 1
        self.preview_stop.set()
        if self.preview_future:
            self.preview_future.cancel()
        self.delay.start()

    def render(self) -> None:
        s = self.sheet
        if not s:
            return
        gen = self.generation
        token = Event()
        self.preview_stop = token
        ids = self.selected()
        is_virtual = self.active_group in (VIRTUAL_OUTFIT_GROUP, VIRTUAL_SCALE_GROUP)
        face = False if is_virtual else is_expression_group(self.active_group)
        fixed = (
            ()
            if is_virtual
            else tuple(sorted(self.checked - set(self.groups.get(self.active_group, ()))))
        )
        if is_virtual:
            self.proof_keys = {
                val: self._vthumb_key(vent.sheet)
                for val, (vent, _it) in self.variant_tiles.items()
            }
            missing_variants = [
                (vent, key)
                for val, (vent, _it) in self.variant_tiles.items()
                if (key := self._vthumb_key(vent.sheet)) not in self.thumb_cache
            ]
            missing = []
        else:
            self.proof_keys = {
                i: (fixed, i) if face else s.layers[i].asset.thumb
                for i in self.tile_items
            }
            missing_variants = []
            missing = [
                (i, key)
                for i, key in self.proof_keys.items()
                if key not in (self.face_cache if face else self.thumb_cache)
            ]
        frame_subject = self.need_fit

        def work():
            from PIL import Image

            try:
                thumbs = {}
                tiles = {}
                composed = compose(s, ids, token)
                im = (
                    rgba(composed),
                    composed.getchannel("A").getbbox() if frame_subject else None,
                )
                check(token)
                self.bus.preview.emit(gen, im, {}, "")
                for vent, key in missing_variants:
                    check(token)
                    vim = compose(vent.sheet, vent.sheet.defaults(), token)
                    vbox = vim.getchannel("A").getbbox()
                    if vbox and vbox != (0, 0, *vim.size):
                        vim = vim.crop(vbox)
                    vim.thumbnail((224, 224), Image.Resampling.LANCZOS)
                    thumbs[key] = rgba(vim)
                    if len(thumbs) == 6:
                        self.bus.preview.emit(gen, None, thumbs, "")
                        thumbs = {}
                for i, key in missing:
                    check(token)
                    if face:
                        thumbs[key] = rgba(face_preview(s, i, fixed, token, tiles))
                    else:
                        with s.layers[i].asset.open_thumb() as thumb:
                            thumbs[key] = rgba(thumb.convert("RGBA"))
                    if len(thumbs) == 9:
                        self.bus.preview.emit(gen, None, thumbs, "")
                        thumbs = {}
                if thumbs:
                    self.bus.preview.emit(gen, None, thumbs, "")
            except Cancelled:
                pass
            except Exception as e:
                self.bus.preview.emit(gen, None, {}, str(e))

        self.preview_future = self.preview_pool.submit(work)

    def receive_preview(self, gen: int, im, thumbs: dict, error: str) -> None:
        if gen != self.generation:
            return
        if error:
            self.message(error, "error")
            return
        if im is not None:
            self.canvas.show_image(im[0], self.need_fit, im[1])
            self.need_fit = False
        if len(self.face_cache) > 512:
            self.face_cache.clear()
        for p, image in thumbs.items():
            (self.face_cache if isinstance(p, tuple) else self.thumb_cache)[p] = QIcon(
                QPixmap.fromImage(image)
            )
        for i, it in self.tile_items.items():
            key = self.proof_keys.get(i)
            if key is None:
                continue
            ico = (self.face_cache if isinstance(key, tuple) else self.thumb_cache).get(
                key
            )
            if ico:
                it.setIcon(ico)
        for val, (_vent, it) in self.variant_tiles.items():
            key = self.proof_keys.get(val)
            if key is not None and key in self.thumb_cache:
                it.setIcon(self.thumb_cache[key])

    def _current_pose_export_stem(self) -> str:
        base = self.poses.currentText()
        if self.pose_sheet and getattr(self.pose_sheet, "variants", ()):
            parts = [base]
            if self.cur_outfit and self.cur_outfit != "默认":
                parts.append(self.cur_outfit)
            if self.cur_scale and self.cur_scale != "标准":
                parts.append(self.cur_scale)
            return "-".join(parts)
        return base

    def save_one(self, layered: bool) -> None:
        s = self.sheet
        if not s:
            return
        ids = self.selected()
        ext = "psd" if layered else "png"
        if not ids and not layered:
            self.message("请先勾选要导出的图层", "warn")
            return
        name = filename(self.titles[s.character] + "-" + self._current_pose_export_stem())
        dst = QFileDialog.getSaveFileName(
            self, "导出图像", name + "." + ext, f"{ext.upper()} (*.{ext})"
        )[0]
        if not dst:
            return
        path = Path(dst)
        trim = self.prefs.trim_enabled()

        def write(stop):
            if layered:
                psd(path, s, ids, stop, self.bus.progress.emit)
            else:
                png(path, s, ids, stop, trim)
            return path

        self.start("导出 " + ext.upper(), write)

    def open_ext_export_menu(self) -> None:
        menu = QMenu(self)
        for rec, exp in MANAGER.active_exporters():
            ext = exp.file_extension.lstrip(".")
            action = menu.addAction(f"导出 {exp.format_label} (.{ext})")
            action.setEnabled(self.sheet is not None)
            action.triggered.connect(lambda _, r=rec, e=exp: self._export_plugin(r, e, False))
            if exp.supports_batch and self.queue:
                action = menu.addAction(f"队列批量导出 {exp.format_label}（{len(self.queue)} 项）")
                action.triggered.connect(lambda _, r=rec, e=exp: self._export_plugin(r, e, True))
        menu.exec(self.ext_export_btn.mapToGlobal(self.ext_export_btn.rect().bottomLeft()))
        menu.deleteLater()

    def _export_plugin(self, rec, exp, batch_mode: bool) -> None:
        ext = exp.file_extension.lstrip(".")
        if not re.fullmatch(r"[a-zA-Z0-9]+(?:\.[a-zA-Z0-9]+)*", ext):
            self.message("插件声明的导出扩展名无效", "error")
            return
        if batch_mode:
            entries = tuple(self.queue)
            chosen = QFileDialog.getExistingDirectory(self, "选择队列导出目录")
        else:
            s, ids = self.sheet, self.selected()
            if not s or not ids:
                self.message("请先勾选要导出的图层", "warn")
                return
            title = filename(self.titles[s.character] + "-" + self._current_pose_export_stem())
            entries = ((s, ids, title),)
            chosen = QFileDialog.getSaveFileName(self, "导出 " + exp.format_label,
                f"{title}.{ext}", f"{exp.format_label} (*.{ext})")[0]
        if not chosen or not entries:
            return
        dst = Path(chosen)
        trim = self.prefs.trim_enabled()
        root = self.loaded_root or entries[0][0].source or Path.cwd()
        root = root if root.is_dir() else root.parent
        mode = self.loaded_job.asset_mode if self.loaded_job else self.asset_mode
        project = self.loaded_job.project_dir if self.loaded_job else None
        workers = self.prefs.workers()

        def write(stop):
            ctx = MANAGER.make_context(rec, game_root=root, selected_path=dst,
                asset_mode=mode, project_dir=project, workers=workers, stop=stop,
                log=self.bus.log.emit, progress=self.bus.progress.emit)

            def request(s, ids, path):
                return SingleExportRequest(path, s.character, s.name, s.size, tuple(ids), trim,
                    _compose_fn=lambda trim_flag: compose(s, ids, stop, trim_flag), _sheet_obj=s)

            if batch_mode:
                items = tuple(request(s, ids, dst / f"{i:04d}-{filename(title)}.{ext}")
                              for i, (s, ids, title) in enumerate(entries, 1))
                return exp.export_batch(BatchExportRequest(dst, items, trim), ctx)
            s, ids, _ = entries[0]
            return exp.export_single(request(s, ids, dst), ctx)

        self.start("导出 " + exp.format_label, write)

    def _append_entries(self, entries: list[tuple[object, tuple[int, ...], str]]) -> None:
        existing = {(id(old), k) for old, k, _ in self.queue}
        added = 0
        for s, ids, title in entries:
            if ids and (id(s), ids) not in existing:
                self.queue.append((s, ids, title))
                existing.add((id(s), ids))
                added += 1
        self.set_buttons()
        self.message(f"已加入 {added} 项（队列共 {len(self.queue)} 项）", "success")

    @staticmethod
    def _sheet_ids_for_expr_offset(vs, expr_offset: int | None) -> tuple[int, ...]:
        base = {
            i
            for i in vs.defaults()
            if not is_expression_group(vs.layers[i].group)
        }
        e_ids = [i for i, l in enumerate(vs.layers) if is_expression_group(l.group)]
        if e_ids and expr_offset is not None:
            base.add(e_ids[expr_offset] if expr_offset < len(e_ids) else e_ids[0])
        return tuple(sorted(base))

    def add_queue(self, variants: bool) -> None:
        s = self.sheet
        if not s:
            return
        role_title = self.titles[s.character]
        pose_base = self.poses.currentText()

        if variants and self.pose_sheet and getattr(self.pose_sheet, "variants", ()):
            cur_expr_ids = [
                i for i, l in enumerate(s.layers) if is_expression_group(l.group)
            ]
            sel_expr = [i for i in cur_expr_ids if i in self.checked]
            expr_off = (
                cur_expr_ids.index(sel_expr[0])
                if sel_expr
                else (None if cur_expr_ids else self.last_expr_offset)
            )
            if self.active_group == VIRTUAL_OUTFIT_GROUP:
                entries = []
                for out_name in dict.fromkeys(v.outfit for v in self.pose_sheet.variants):
                    vent = self._resolve_variant(self.pose_sheet, out_name, self.cur_scale)
                    ids = self._sheet_ids_for_expr_offset(vent.sheet, expr_off)
                    entries.append((vent.sheet, ids, f"{role_title} / {vent.sheet.name}"))
                self._append_entries(entries)
                return
            if self.active_group == VIRTUAL_SCALE_GROUP:
                entries = []
                for vent, _it in self.variant_tiles.values():
                    ids = self._sheet_ids_for_expr_offset(vent.sheet, expr_off)
                    entries.append((vent.sheet, ids, f"{role_title} / {vent.sheet.name}"))
                self._append_entries(entries)
                return

        current = self.selected()
        items = [current]
        if variants and self.active_group in self.groups:
            fixed = self.checked - set(self.groups[self.active_group])
            items = [tuple(sorted(fixed | {i})) for i in self.groups[self.active_group]]
        pose_text = self._current_pose_export_stem()
        self._append_entries(
            [(s, ids, f"{role_title} / {pose_text}") for ids in items if ids]
        )

    def _character_batches(self, role_key: str) -> dict[str, list[tuple[object, tuple[int, ...], str]]]:
        role_title = self.titles[role_key]
        pose_indices = self.by_role[role_key]
        defaults_plan = []
        expr_plan = []
        outfit_plan = []
        full_plan = []

        target_scale = (
            self.cur_scale
            if (self.pose_sheet and self.pose_sheet.character == role_key and self.cur_scale)
            else "标准"
        )

        for pose_idx, sheet_idx in enumerate(pose_indices):
            pose_s = self.sheets[sheet_idx]
            if getattr(pose_s, "variants", ()):
                outfits = list(dict.fromkeys(v.outfit for v in pose_s.variants))
                def_var = self._resolve_variant(
                    pose_s,
                    self._default_variant(pose_s).outfit,
                    target_scale,
                )
                def_s = def_var.sheet
                def_base = tuple(sorted(def_s.defaults()))
                defaults_plan.append((def_s, def_base, f"{role_title} / {def_s.name}"))

                def_expr_ids = [
                    i for i, l in enumerate(def_s.layers) if is_expression_group(l.group)
                ]
                if len(def_expr_ids) > 1:
                    fixed_e = set(def_base) - set(def_expr_ids)
                    for ei in def_expr_ids:
                        expr_plan.append(
                            (def_s, tuple(sorted(fixed_e | {ei})), f"{role_title} / {def_s.name}")
                        )
                else:
                    expr_plan.append((def_s, def_base, f"{role_title} / {def_s.name}"))

                for out_name in outfits:
                    ov = self._resolve_variant(pose_s, out_name, target_scale)
                    osheet = ov.sheet
                    obase = tuple(sorted(osheet.defaults()))
                    outfit_plan.append((osheet, obase, f"{role_title} / {osheet.name}"))
                    oe_ids = [
                        i for i, l in enumerate(osheet.layers) if is_expression_group(l.group)
                    ]
                    if len(oe_ids) > 1:
                        ofixed = set(obase) - set(oe_ids)
                        for ei in oe_ids:
                            full_plan.append(
                                (osheet, tuple(sorted(ofixed | {ei})), f"{role_title} / {osheet.name}")
                            )
                    else:
                        full_plan.append((osheet, obase, f"{role_title} / {osheet.name}"))
                continue

            s = pose_s
            pose_label = f"{role_title} / {self.pose_title(s, pose_idx)}"
            base = set(s.defaults())
            defaults_plan.append((s, tuple(sorted(base)), pose_label))

            grouped: dict[tuple[str, ...], list[int]] = defaultdict(list)
            for i, l in enumerate(s.layers):
                grouped[l.group].append(i)

            expr_groups = [
                (g, ids) for g, ids in grouped.items() if is_expression_group(g) and len(ids) > 1
            ]
            outfit_groups = [
                (g, ids) for g, ids in grouped.items() if is_outfit_group(g) and len(ids) > 1
            ]
            if not expr_groups:
                other_multi = [
                    (g, ids)
                    for g, ids in grouped.items()
                    if len(ids) > 1 and not is_outfit_group(g)
                ]
                if other_multi:
                    expr_groups = [max(other_multi, key=lambda kv: len(kv[1]))]

            main_expr = max(expr_groups, key=lambda kv: len(kv[1])) if expr_groups else None
            main_outfit = max(outfit_groups, key=lambda kv: len(kv[1])) if outfit_groups else None

            if main_expr:
                eg, e_ids = main_expr
                fixed_e = base - set(e_ids)
                for ei in e_ids:
                    expr_plan.append((s, tuple(sorted(fixed_e | {ei})), pose_label))
            else:
                expr_plan.append((s, tuple(sorted(base)), pose_label))

            if main_outfit:
                og, o_ids = main_outfit
                fixed_o = base - set(o_ids)
                for oi in o_ids:
                    outfit_plan.append((s, tuple(sorted(fixed_o | {oi})), pose_label))
            else:
                outfit_plan.append((s, tuple(sorted(base)), pose_label))

            if main_outfit and main_expr:
                _, o_ids = main_outfit
                _, e_ids = main_expr
                fixed_both = base - set(o_ids) - set(e_ids)
                for oi in o_ids:
                    for ei in e_ids:
                        full_plan.append(
                            (s, tuple(sorted(fixed_both | {oi, ei})), pose_label)
                        )
            elif main_expr:
                full_plan.extend(
                    item for item in expr_plan if item[0] is s
                )
            elif main_outfit:
                full_plan.extend(
                    item for item in outfit_plan if item[0] is s
                )
            else:
                full_plan.append((s, tuple(sorted(base)), pose_label))

        return {
            "expr": expr_plan,
            "full": full_plan,
            "outfit": outfit_plan,
            "default": defaults_plan,
        }

    def add_character_queue(self) -> None:
        if not self.sheet:
            return
        plans = self._character_batches(self.sheet.character)
        n_def = len(plans["default"])
        n_exp = len(plans["expr"])
        n_out = len(plans["outfit"])
        n_full = len(plans["full"])

        if n_full == n_def and n_exp == n_def and n_out == n_def:
            self._append_entries(plans["default"])
            return

        m = QMenu(self)
        if n_exp > n_def:
            m.addAction(
                f"全部姿态表情差分（默认服装，{n_exp} 项）",
                lambda: self._append_entries(plans["expr"]),
            )
        if n_full > max(n_exp, n_out) and n_full <= 30000:
            m.addAction(
                f"全部姿态服装 × 表情组合（{n_full} 项）",
                lambda: self._append_entries(plans["full"]),
            )
        if n_out > n_def:
            m.addAction(
                f"全部姿态服装差分（默认表情，{n_out} 项）",
                lambda: self._append_entries(plans["outfit"]),
            )
        m.addAction(
            f"仅各姿态默认立绘（{n_def} 项）",
            lambda: self._append_entries(plans["default"]),
        )
        m.exec(self.add_role_btn.mapToGlobal(self.add_role_btn.rect().topLeft()))

    def show_queue(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("批量队列")
        dlg.resize(520, 400)
        v = column(dlg, 18, 12)
        v.addWidget(label(f"批量队列（{len(self.queue)} 项）", "section"))

        card = QFrame()
        card.setObjectName("card")
        cv = column(card, 8, 4)
        ls = QListWidget()
        cv.addWidget(ls)
        v.addWidget(card, 1)

        pad = max(2, len(str(len(self.queue))))
        for n, (_, ids, title) in enumerate(self.queue, 1):
            ls.addItem(f"{n:0{pad}d}  {title}（{len(ids)} 层）")

        row = QHBoxLayout()
        row.setSpacing(8)

        def remove():
            n = ls.currentRow()
            if n >= 0:
                self.queue.pop(n)
                ls.takeItem(n)
                self.set_buttons()

        def clear_all():
            self.queue.clear()
            ls.clear()
            self.set_buttons()

        row.addWidget(btn("移除选中", remove, None, "secondary"))
        row.addWidget(btn("清空", clear_all, None, "quiet"))
        row.addStretch()
        row.addWidget(btn("选择目录导出…", dlg.accept, "export", "primary"))
        v.addLayout(row)

        if not dlg.exec() or not self.queue:
            return
        folder = QFileDialog.getExistingDirectory(self, "选择导出目录")
        if not folder:
            return
        snapshot = [(s, ids) for s, ids, _ in self.queue]
        trim = self.prefs.trim_enabled()
        workers = self.prefs.workers()
        self.start(
            "批量导出 PNG",
            lambda stop: batch(
                Path(folder), snapshot, stop, self.bus.progress.emit, workers, trim
            ),
        )

    def closeEvent(self, e) -> None:
        if self.stop:
            self.closing = True
            self.cancel()
            e.ignore()
            return
        QApplication.instance().removeEventFilter(self)
        self.delay.stop()
        self.preview_stop.set()
        self.avatar_stop.set()
        self.preview_pool.shutdown(wait=True, cancel_futures=True)
        self.pool.shutdown(wait=False, cancel_futures=True)
        e.accept()


def main() -> int:
    if any(arg.startswith("--plugin-") for arg in sys.argv[1:]):
        from .mdk import run_mdk_cli

        return run_mdk_cli(sys.argv[1:])
    app = QApplication(sys.argv)
    app.setApplicationName("VNForge")
    app.setStyle(WorkshopStyle("Fusion"))
    app.setStyleSheet(STYLE)
    win = Workshop()
    win.show()
    if len(sys.argv) > 1:
        QTimer.singleShot(0, lambda: win.open_path(sys.argv[1]))
    return app.exec()

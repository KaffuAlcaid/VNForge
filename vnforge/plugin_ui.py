"""插件管理、声明式设置与按需刷新的市场。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout,
    QLineEdit, QMessageBox, QProgressBar, QScrollArea, QSpinBox, QStackedWidget,
    QTabBar, QWidget,
)

from .api.v1 import API_VERSION_STR, check_api_compatibility
from .loader import MANAGER, PluginRecord, plugins_root
from .marketplace import (
    DEFAULT_REGISTRY_URL, fetch_registry, fetch_url_bytes, install_plugin_from_file,
    install_plugin_from_zip_bytes, uninstall_plugin, version_tuple,
)
from .media import Cancelled, check
from .options import Preferences
from .widgets import btn, column, icon, label


def _text(value, style="muted"):
    w = label(value, style)
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setWordWrap(True)
    return w


def _scroll(layout):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    body = QWidget()
    cards = column(body, 4, 8)
    cards.setAlignment(Qt.AlignmentFlag.AlignTop)
    area.setWidget(body)
    layout.addWidget(area, 1)
    return cards


def _clear(layout):
    while layout.count():
        w = layout.takeAt(0).widget()
        w.hide()
        w.deleteLater()


def _card(layout, name, badges):
    frame = QFrame()
    frame.setObjectName("card")
    content = column(frame, 12, 7)
    head = QHBoxLayout()
    head.addWidget(_text(name, "cardTitle"), 1)
    for value in badges:
        head.addWidget(_text(value, "badge"))
    content.addLayout(head)
    layout.addWidget(frame)
    return content


def _homepage(row, homepage):
    url = QUrl(homepage)
    if url.scheme().lower() in ("http", "https") and url.host():
        row.addWidget(btn("主页", lambda: QDesktopServices.openUrl(url), None, "quiet"))


class PluginConfigDialog(QDialog):
    def __init__(self, record: PluginRecord, parent=None):
        super().__init__(parent)
        m = record.manifest
        self.setWindowTitle(f"{m.name} 设置")
        self.setMinimumWidth(440)
        layout = column(self, 16, 12)
        layout.addWidget(_text(self.windowTitle(), "section"))
        card = QFrame()
        card.setObjectName("card")
        form = QFormLayout(card)
        self.readers = {}
        values = MANAGER.get_plugin_settings(m)
        for field in m.settings:
            value = values[field.key]
            if field.kind == "bool":
                editor = QCheckBox()
                editor.setChecked(bool(value))
                read = editor.isChecked
            elif field.kind == "int":
                editor = QSpinBox()
                editor.setRange(-1000000, 1000000)
                editor.setValue(int(value))
                read = editor.value
            elif field.kind == "select":
                editor = QComboBox()
                editor.addItems(field.options)
                editor.setCurrentText(str(value))
                read = editor.currentText
            else:
                editor = QLineEdit(str(value))
                read = editor.text
            editor.setToolTip(field.description)
            self.readers[field.key] = read
            if field.kind in ("file", "dir"):
                row = QHBoxLayout()
                row.addWidget(editor, 1)
                row.addWidget(btn("浏览…", partial(self._browse, field, editor)))
                form.addRow(field.label, row)
            else:
                form.addRow(field.label, editor)
        layout.addWidget(card)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(btn("取消", self.reject))
        row.addWidget(btn("保存", self.accept, None, "primary"))
        layout.addLayout(row)
        self.plugin_id = m.id

    def _browse(self, field, editor):
        if field.kind == "dir":
            path = QFileDialog.getExistingDirectory(self, field.label, editor.text())
        else:
            path = QFileDialog.getOpenFileName(self, field.label, editor.text(), field.file_filter)[0]
        if path:
            editor.setText(path)

    def accept(self):
        MANAGER.save_plugin_settings(self.plugin_id, {k: read() for k, read in self.readers.items()})
        super().accept()


class _MarketSignals(QObject):
    progress = Signal(int, int)
    finished = Signal(str, object, object)


class PluginCenterDialog(QDialog):
    def __init__(self, prefs: Preferences, parent=None):
        super().__init__(parent)
        self.setWindowTitle("插件中心")
        self.setWindowIcon(icon("plugin"))
        self.setMinimumSize(680, 520)
        self.prefs = prefs
        self.entries = None
        self.stop = None
        self.closing = False
        self.pool = ThreadPoolExecutor(1)
        self.signals = _MarketSignals(self)
        self.signals.progress.connect(self._progress)
        self.signals.finished.connect(self._finished)
        layout = column(self, 16, 10)
        head = QHBoxLayout()
        head.addWidget(label("插件中心", "section"))
        head.addWidget(label(f"API v{API_VERSION_STR}", "badge"))
        head.addStretch()
        layout.addLayout(head)
        self.tabs = QTabBar()
        self.tabs.addTab("已安装")
        self.tabs.addTab("插件市场")
        layout.addWidget(self.tabs)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        self.tabs.currentChanged.connect(self.pages.setCurrentIndex)

        self.installed = QWidget()
        self.pages.addWidget(self.installed)
        local = column(self.installed, 0, 8)
        row = QHBoxLayout()
        row.addWidget(btn("从本地 ZIP 安装…", self._local_install, "plugin"))
        row.addWidget(btn("打开 plugins 目录", self._open_folder, "open"))
        row.addWidget(btn("重新扫描", self._rescan, "refresh"))
        row.addStretch()
        local.addLayout(row)
        self.local_cards = _scroll(local)

        market = QWidget()
        self.pages.addWidget(market)
        remote = column(market, 0, 8)
        row = QHBoxLayout()
        row.addWidget(label("索引地址"))
        self.url = QLineEdit(prefs.get("registry_url", DEFAULT_REGISTRY_URL))
        row.addWidget(self.url, 1)
        self.reset = btn("重置默认", lambda: self.url.setText(DEFAULT_REGISTRY_URL))
        row.addWidget(self.reset)
        remote.addLayout(row)
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索名称、ID、作者、标签或简介")
        row.addWidget(self.search, 1)
        self.refresh = btn("刷新市场", self._refresh, "refresh", "primary")
        row.addWidget(self.refresh)
        self.cancel = btn("取消", self._cancel)
        row.addWidget(self.cancel)
        self.cancel.hide()
        remote.addLayout(row)
        self.status = _text("")
        remote.addWidget(self.status)
        self.meter = QProgressBar()
        remote.addWidget(self.meter)
        self.meter.hide()
        self.market_cards = _scroll(remote)
        self.search.textChanged.connect(self._market_list)
        self.url.textChanged.connect(self._source_changed)
        MANAGER.ensure_loaded()
        self._installed_list()
        self._market_list()

    def _source_changed(self):
        self.prefs.set("registry_url", self.url.text().strip() or DEFAULT_REGISTRY_URL)
        self.entries = None
        self.status.clear()
        self._market_list()

    def _installed_list(self):
        _clear(self.local_cards)
        if not MANAGER.records:
            self.local_cards.addWidget(_text("尚未安装插件。可以从本地 ZIP 安装，也可以在插件市场选择插件。"))
        for rec in MANAGER.records.values():
            m = rec.manifest
            content = _card(self.local_cards, m.name, (f"v{m.version}",
                "Python 纯脚本" if m.runtime == "python" else "Native 原生程序"))
            content.addWidget(_text(f"{m.id}　作者：{m.author or '未填写'}　许可：{m.license or '未填写'}"))
            if m.description:
                content.addWidget(_text(m.description))
            if not rec.compatible or rec.error:
                err = _text(rec.error or "当前宿主与插件不兼容")
                err.setStyleSheet("color:#FCA5A5")
                content.addWidget(err)
            row = QHBoxLayout()
            row.addStretch()
            enabled = QCheckBox("启用")
            enabled.setChecked(rec.enabled)
            enabled.setEnabled(rec.compatible)
            enabled.toggled.connect(partial(self._enable, m.id))
            row.addWidget(enabled)
            if m.settings:
                row.addWidget(btn("设置", lambda _, r=rec: PluginConfigDialog(r, self).exec()))
            _homepage(row, m.homepage)
            remove = btn("卸载", partial(self._remove, m.id), "trash", "quiet")
            remove.setEnabled(rec.folder.resolve() == (plugins_root() / m.id).resolve())
            row.addWidget(remove)
            content.addLayout(row)

    def _enable(self, pid, enabled):
        MANAGER.set_enabled(pid, enabled)
        self._installed_list()

    def _rescan(self):
        MANAGER.reload()
        self._installed_list()
        self._market_list()

    def _open_folder(self):
        root = plugins_root()
        root.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(root)))

    def _local_install(self):
        path = QFileDialog.getOpenFileName(self, "选择本地插件", "", "插件压缩包 (*.zip)")[0]
        if path:
            try:
                install_plugin_from_file(Path(path))
            except Exception as exc:
                QMessageBox.warning(self, "安装失败", str(exc))
            self._installed_list()
            self._market_list()

    def _remove(self, pid):
        if QMessageBox.question(self, "卸载插件", f"确定卸载 {pid} 吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            try:
                uninstall_plugin(pid)
            except OSError as exc:
                QMessageBox.warning(self, "卸载失败", str(exc))
            self._installed_list()
            self._market_list()

    def _market_list(self):
        _clear(self.market_cards)
        if self.entries is None:
            self.market_cards.addWidget(_text("点击『刷新市场』拉取最新插件索引（主程序默认离线）。"))
            return
        query = self.search.text().strip().casefold()
        for e in self.entries:
            if query not in " ".join((e.name, e.id, e.author, *e.tags, e.description)).casefold():
                continue
            v = e.latest_compatible()
            if v is None:
                continue
            ok, reason = check_api_compatibility(v.min_api)
            tier = {"official": "官方维护", "verified": "已核验"}.get(e.trust_tier, "社区投稿")
            content = _card(self.market_cards, e.name, (f"v{v.version}", tier,
                "纯脚本" if e.runtime == "python" else "原生程序"))
            size = f"{v.size:,} 字节" if v.size else "大小未知"
            content.addWidget(_text(f"{e.id}　作者：{e.author}　许可：{e.license or '未填写'}　{size}"))
            if e.description:
                content.addWidget(_text(e.description))
            row = QHBoxLayout()
            row.addStretch()
            _homepage(row, e.homepage)
            installed = MANAGER.records.get(e.id)
            update = installed and version_tuple(v.version) > version_tuple(installed.manifest.version)
            title = ("不兼容" if not ok else "安装" if not installed else
                     f"更新至 v{v.version}" if update else "已安装")
            action = btn(title, partial(self._install, e, v), None, "secondary")
            action.setEnabled(self.stop is None and ok and (not installed or bool(update)))
            action.setToolTip(reason)
            row.addWidget(action)
            content.addLayout(row)
        if not self.market_cards.count():
            self.market_cards.addWidget(_text("没有符合条件的插件。" if query else "此索引尚无可用插件。"))

    def _refresh(self):
        url = self.url.text().strip() or DEFAULT_REGISTRY_URL
        self._start("刷新市场", lambda stop: fetch_registry(url, stop))

    def _install(self, entry, ver):
        if entry.runtime == "bridge" and entry.trust_tier != "official":
            reply = QMessageBox.warning(self, "安装第三方原生插件",
                f"{entry.name} 包含第三方编译的可执行文件（.exe 或 .dll），杀毒软件可能拦截。"
                "请查看作者仓库与开源源码，确认信任后再安装。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if reply != QMessageBox.StandardButton.Yes:
                return
        progress = self.signals.progress.emit

        def install(stop):
            raw = fetch_url_bytes(ver.download_url, stop, progress=progress)
            check(stop)
            return install_plugin_from_zip_bytes(raw, expected_id=entry.id,
                expected_sha256=ver.sha256, expected_runtime=entry.runtime, expected_version=ver.version)

        self._start("安装插件", install)

    def _start(self, action, fn):
        if self.stop is not None:
            return
        stop = self.stop = Event()
        self._busy(True)
        self.status.setText(action + "…")
        finished = self.signals.finished.emit

        def worker():
            try:
                result = fn(stop)
            except Exception as exc:
                finished(action, None, exc)
            else:
                finished(action, result, None)

        self.pool.submit(worker)

    def _busy(self, busy):
        for w in (self.installed, self.url, self.reset, self.refresh):
            w.setEnabled(not busy)
        self.cancel.setVisible(busy)
        self.cancel.setEnabled(busy)
        self.meter.setVisible(busy)
        self.meter.setRange(0, 0)
        self._market_list()

    def _progress(self, done, total):
        if self.stop is None or self.stop.is_set():
            return
        self.meter.setRange(0, total)
        self.meter.setValue(done)
        self.status.setText(f"已下载 {done:,} 字节" + (f" / {total:,} 字节" if total else ""))

    def _finished(self, action, result, exc):
        self.stop = None
        if self.closing:
            self.reject()
            return
        if isinstance(exc, Cancelled):
            self.status.setText("已取消")
        elif exc is not None:
            self.status.setText(f"{action}失败：{exc}")
        elif action == "刷新市场":
            self.entries = result
            self.status.setText(f"索引包含 {len(result)} 个插件")
        else:
            self.status.setText(f"已安装 {result.name} v{result.version}")
            self._installed_list()
        self._busy(False)

    def _cancel(self):
        if self.stop is not None:
            self.stop.set()
            self.cancel.setEnabled(False)
            self.status.setText("正在取消…")

    def reject(self):
        if self.stop is not None:
            self.closing = True
            self._cancel()
            return
        self.pool.shutdown(wait=False, cancel_futures=True)
        super().reject()

    def closeEvent(self, event):
        if self.stop is not None:
            event.ignore()
            self.reject()
        else:
            super().closeEvent(event)

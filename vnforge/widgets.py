from __future__ import annotations

from PySide6.QtCore import (
    QEvent,
    QPoint,
    QRect,
    QRectF,
    QSize,
    QSortFilterProxyModel,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QProxyStyle,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

ACC = "#6366F1"
BG_CANVAS = "#111215"
BG_SIDE = "#181A1F"
BG_CARD = "#22252C"

DATA = Qt.ItemDataRole.UserRole
ROLE_CHECKED = DATA + 1
ROLE_HIDE_LABEL = DATA + 2
ROLE_SUBTITLE = DATA + 3
ROLE_HASH_HINT = DATA + 4

PATHS = {
    "layers": '<path d="m3 8 9-5 9 5-9 5zM3 12l9 5 9-5M3 16l9 5 9-5"/>',
    "folder": '<path d="M3 7V5h6l2 3h10v11H3z"/>',
    "open": '<path d="M3 17V5h6l2 3h6v3M3 19l3-8h16l-4 8z"/>',
    "settings": '<path d="M4 6h7m5 0h4M4 12h2m5 0h9M4 18h9m5 0h2"/><circle cx="13" cy="6" r="2"/><circle cx="8" cy="12" r="2"/><circle cx="15" cy="18" r="2"/>',
    "search": '<circle cx="10" cy="10" r="6"/><path d="m15 15 5 5"/>',
    "fit": '<path d="M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5"/>',
    "plus": '<path d="M5 12h14M12 5v14"/>',
    "minus": '<path d="M5 12h14"/>',
    "export": '<path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/>',
    "stack": '<path d="m3 8 9-5 9 5-9 5zM3 13l9 5 9-5"/>',
    "log": '<path d="m4 7 4 4-4 4m7 1h8"/>',
    "window": '<rect x="6" y="6" width="12" height="12" rx="1.5"/>',
    "close": '<path d="m6 6 12 12M18 6 6 18"/>',
    "queue": '<path d="M4 6h11M4 12h9M4 18h7m7-4v7m-3-3h6"/>',
    "archive": '<rect x="4" y="5" width="16" height="15" rx="2"/><path d="M3 5V3h18v2M9 10h6"/>',
    "bolt": '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>',
    "check": '<path d="m4 12 5 5L20 6"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 16v-4m0-4h.01"/>',
    "link": '<path d="M14 4h6v6m0-6L10 14M18 13v6a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h6"/>',
    "plugin": '<path d="M12 2v3m0 14v3M2 12h3m14 0h3M7 7h10v10H7z"/>',
    "refresh": '<path d="M20 11A8 8 0 0 0 6.3 6.3L4 8.5M4 4v4.5h4.5M4 13a8 8 0 0 0 13.7 4.7L20 15.5M20 20v-4.5h-4.5"/>',
    "trash": '<path d="M4 7h16M9 7V4h6v3m-8 0 1 13h8l1-13"/>',
}


def icon(name: str, color: str = "#C8CAD6", size: int = 20) -> QIcon:
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'fill="none" stroke="{color}" stroke-width="1.75" '
        f'stroke-linejoin="round" stroke-linecap="round">{PATHS[name]}</svg>'
    )
    pm = QPixmap(size * 2, size * 2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    QSvgRenderer(svg.encode()).render(p)
    p.end()
    pm.setDevicePixelRatio(2)
    return QIcon(pm)


def label(text: str, name: str = "") -> QLabel:
    w = QLabel(text)
    if name:
        w.setObjectName(name)
    return w


def btn(text: str, fn, glyph: str | None = None, kind: str = "secondary") -> QPushButton:
    w = QPushButton(text)
    w.setObjectName(kind or "secondary")
    w.setCursor(Qt.CursorShape.PointingHandCursor)
    if glyph:
        fg = "#FFFFFF" if kind == "primary" else "#D0D3E0"
        w.setIcon(icon(glyph, fg))
        w.setIconSize(QSize(16, 16))
    w.clicked.connect(fn)
    return w


def tool(glyph: str, hint: str, fn, kind: str = "iconBtn") -> QToolButton:
    w = QToolButton()
    w.setObjectName(kind)
    w.setIcon(icon(glyph))
    w.setIconSize(QSize(16, 16))
    w.setToolTip(hint)
    w.setAccessibleName(hint)
    w.setCursor(Qt.CursorShape.PointingHandCursor)
    w.clicked.connect(fn)
    return w


def column(widget: QWidget, margin: int = 0, spacing: int = 0) -> QVBoxLayout:
    v = QVBoxLayout(widget)
    v.setContentsMargins(margin, margin, margin, margin)
    v.setSpacing(spacing)
    return v


class WorkshopStyle(QProxyStyle):
    """Ensure crisp vector QCheckBox indicators in dark mode on every DPI."""

    def drawPrimitive(self, element, option, painter, widget=None):
        if element == QStyle.PrimitiveElement.PE_IndicatorCheckBox:
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            rect = QRectF(option.rect).adjusted(1.5, 1.5, -1.5, -1.5)
            enabled = bool(option.state & QStyle.StateFlag.State_Enabled)
            hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
            checked = bool(option.state & QStyle.StateFlag.State_On)
            indeterminate = bool(option.state & QStyle.StateFlag.State_NoChange)

            if checked or indeterminate:
                fill = QColor(ACC if enabled else "#3E4063")
                border = QColor("#818CF8" if hovered and enabled else fill)
                painter.setBrush(fill)
                painter.setPen(QPen(border, 1.4))
                painter.drawRoundedRect(rect, 4.5, 4.5)
                pen = QPen(QColor("#FFFFFF" if enabled else "#9CA0B3"), 1.9)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                if checked:
                    path = QPainterPath()
                    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
                    path.moveTo(x + w * 0.24, y + h * 0.53)
                    path.lineTo(x + w * 0.44, y + h * 0.73)
                    path.lineTo(x + w * 0.78, y + h * 0.30)
                    painter.drawPath(path)
                else:
                    y = rect.center().y()
                    painter.drawLine(
                        QPoint(round(rect.left() + 4), round(y)),
                        QPoint(round(rect.right() - 4), round(y)),
                    )
            else:
                fill = QColor("#181A1F" if enabled else "#15171C")
                border = QColor(
                    ACC if hovered and enabled else "#565B70" if enabled else "#363946"
                )
                painter.setBrush(fill)
                painter.setPen(QPen(border, 1.5))
                painter.drawRoundedRect(rect, 4.5, 4.5)
            painter.restore()
            return
        super().drawPrimitive(element, option, painter, widget)


class PosePicker(QComboBox):
    """Filterable pose/canvas picker that updates canvas only on selection."""

    def __init__(self):
        super().__init__()
        self.panel = QFrame(self, Qt.WindowType.Popup)
        self.panel.setObjectName("posePopup")
        self.panel.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
        layout = column(self.panel, 8, 6)
        self.query = QLineEdit()
        self.query.setPlaceholderText("搜索姿态或画布…")
        self.query.setClearButtonEnabled(True)
        self.query.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        layout.addWidget(self.query)
        self.results = QListView()
        self.results.setUniformItemSizes(True)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.results.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.model())
        self.proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.results.setModel(self.proxy)
        layout.addWidget(self.results)
        self.empty = label("没有匹配的姿态", "muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty, 1)
        self.query.textChanged.connect(self._filter)
        self.results.clicked.connect(self._choose)
        for widget in (self.query, self.results, self.panel):
            widget.installEventFilter(self)

    def _filter(self, text: str) -> None:
        self.proxy.setFilterFixedString(text.strip())
        has_rows = self.proxy.rowCount() > 0
        self.empty.setVisible(not has_rows)
        self.results.setVisible(has_rows)
        index = self.proxy.mapFromSource(self.model().index(self.currentIndex(), 0))
        self.results.setCurrentIndex(
            index if index.isValid() else self.proxy.index(0, 0)
        )

    def _choose(self, index) -> None:
        if index.isValid():
            self.setCurrentIndex(self.proxy.mapToSource(index).row())
            self.hidePopup()

    def showPopup(self) -> None:
        if not self.count():
            return
        self.query.clear()
        self._filter("")
        self.query.setVisible(self.count() > 8)
        screen = self.screen().availableGeometry()
        top = self.mapToGlobal(QPoint(0, 0))
        below = top.y() + self.height() + 4
        above_space = top.y() - screen.top() - 4
        below_space = screen.bottom() + 1 - below
        row = max(self.results.sizeHintForRow(0), self.fontMetrics().height() + 10)
        height = 16 + min(self.count(), 9) * row
        if self.count() > 8:
            height += self.query.sizeHint().height() + 6
        up = below_space < height and above_space > below_space
        height = min(height, max(above_space if up else below_space, 1))
        width = min(max(self.width(), 236), screen.width())
        x = max(screen.left(), min(top.x(), screen.right() + 1 - width))
        self.panel.setGeometry(x, top.y() - height - 4 if up else below, width, height)
        self.panel.show()
        self.results.scrollTo(
            self.results.currentIndex(), QListView.ScrollHint.PositionAtCenter
        )
        (self.query if self.count() > 8 else self.results).setFocus()

    def hidePopup(self) -> None:
        self.panel.hide()
        super().hidePopup()

    def eventFilter(self, obj, event) -> bool:
        if self.panel.isVisible() and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self.hidePopup()
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._choose(self.results.currentIndex())
                return True
            if obj is self.query and key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                step = 1 if key == Qt.Key.Key_Down else -1
                n = max(
                    0,
                    min(
                        self.results.currentIndex().row() + step,
                        self.proxy.rowCount() - 1,
                    ),
                )
                self.results.setCurrentIndex(self.proxy.index(n, 0))
                return True
        return super().eventFilter(obj, event)


class TitleBar(QFrame):
    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton and self.window().windowHandle():
            self.window().windowHandle().startSystemMove()

    def mouseDoubleClickEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self.window().maximize_toggle()


class ArtMark(QWidget):
    """Layered sprite cards emblem rendered cleanly at any display DPI."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(136, 98)

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(68, 48)
        for angle, dx, dy, fill, line in [
            (-16, -11, 4, "#202330", "#353952"),
            (-7, -4, 2, "#282C3E", "#4A4F75"),
            (3, 5, 0, "#313556", "#818CF8"),
        ]:
            p.save()
            p.translate(dx, dy)
            p.rotate(angle)
            p.setPen(QPen(QColor(line), 1.3))
            p.setBrush(QColor(fill))
            p.drawRoundedRect(QRectF(-32, -29, 64, 58), 8, 8)
            if angle == 3:
                path = QPainterPath()
                path.moveTo(-26, 16)
                path.lineTo(-10, -2)
                path.lineTo(1, 9)
                path.lineTo(12, -9)
                path.lineTo(26, 13)
                path.lineTo(26, 22)
                path.lineTo(-26, 22)
                path.closeSubpath()
                g = QLinearGradient(-26, -8, 22, 22)
                g.setColorAt(0, QColor("#A5B4FC"))
                g.setColorAt(1, QColor(ACC))
                p.fillPath(path, g)
                p.setBrush(QColor("#E0E7FF"))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(QRectF(-20, -18, 8.5, 8.5))
            p.restore()
        p.end()


class DropCard(QFrame):
    clicked = Signal()

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()


class Canvas(QGraphicsView):
    """Maximized vertical sprite canvas with soft dark checkerboard and floating capsule."""

    scaleChanged = Signal(int)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAcceptDrops(False)
        self.viewport().setAcceptDrops(False)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        tile = QPixmap(24, 24)
        tile.fill(QColor("#17191E"))
        p = QPainter(tile)
        p.fillRect(0, 0, 12, 12, QColor("#1E2128"))
        p.fillRect(12, 12, 12, 12, QColor("#1E2128"))
        p.end()
        self.checker = QBrush(tile)

        self.item = None
        self.fitted = True
        self.fit_rect = None

        self.bar = QFrame(self)
        self.bar.setObjectName("capsule")
        v = QHBoxLayout(self.bar)
        v.setContentsMargins(12, 4, 8, 4)
        v.setSpacing(6)
        self.dim = label("", "dim")
        self.zoom = label("100%", "zoom")
        self.zoom.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom.setMinimumWidth(44)
        self.fit_btn = btn("适应窗口", self.fit, "fit", "capsuleBtn")
        for w in (
            self.dim,
            tool("minus", "缩小", lambda: self.step(0.8), "capsuleIcon"),
            self.zoom,
            tool("plus", "放大", lambda: self.step(1.25), "capsuleIcon"),
            self.fit_btn,
        ):
            v.addWidget(w)
        self.scaleChanged.connect(lambda n: self.zoom.setText(f"{n}%"))
        self.bar.hide()

    def drawBackground(self, p: QPainter, rect: QRectF) -> None:
        p.fillRect(rect, QColor(BG_CANVAS))
        if self.item:
            doc = self.item.boundingRect().intersected(rect)
            if not doc.isEmpty():
                p.save()
                r = p.worldTransform().mapRect(doc)
                p.resetTransform()
                p.fillRect(r, self.checker)
                p.restore()

    def step(self, f: float) -> None:
        if self.item and 0.015 < self.transform().m11() * f < 24:
            self.fitted = False
            self.scale(f, f)
            self.scaleChanged.emit(round(100 * self.transform().m11()))

    def fit(self) -> None:
        self.fit_rect = None
        self._fit()

    def _fit(self) -> None:
        if self.item:
            self.resetTransform()
            r = self.fit_rect or self.item.boundingRect()
            f = min(
                (self.viewport().width() - 32) / max(1, r.width()),
                (self.viewport().height() - 64) / max(1, r.height()),
            )
            self.scale(max(0.01, f), max(0.01, f))
            self.centerOn(r.center())
            self.fitted = True
            self.scaleChanged.emit(round(100 * self.transform().m11()))

    def wheelEvent(self, e) -> None:
        self.step(1.15 if e.angleDelta().y() > 0 else 1 / 1.15)
        e.accept()

    def mouseDoubleClickEvent(self, e) -> None:
        self.fit()
        e.accept()

    def _bar(self) -> None:
        self.bar.adjustSize()
        self.bar.move(max(0, (self.viewport().width() - self.bar.width()) // 2), 12)
        self.bar.raise_()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if hasattr(self, "bar"):
            self._bar()
            if self.fitted:
                self._fit()

    def show_image(self, image, fit: bool = False, bounds=None) -> None:
        if self.item is None:
            self.item = self.scene().addPixmap(QPixmap.fromImage(image))
            self.item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        else:
            self.item.setPixmap(QPixmap.fromImage(image))
        self.scene().setSceneRect(self.item.boundingRect())
        self.dim.setText(f"{image.width()} × {image.height()}")
        self.bar.show()
        self._bar()
        if fit:
            self.fit_rect = (
                QRectF(
                    bounds[0], bounds[1], bounds[2] - bounds[0], bounds[3] - bounds[1]
                )
                if bounds
                else None
            )
            self._fit()


class RoleDelegate(QStyledItemDelegate):
    """Character library list card with rounded thumbnail and muted hash subtitles."""

    def sizeHint(self, opt, idx) -> QSize:
        return QSize(opt.rect.width(), 60)

    def paint(self, p: QPainter, opt, idx) -> None:
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        r = QRectF(opt.rect).adjusted(2, 2, -2, -2)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        hovered = bool(opt.state & QStyle.StateFlag.State_MouseOver)

        bg = (
            QColor("#27293A")
            if selected
            else QColor(BG_CARD)
            if hovered
            else QColor("#1D2026")
        )
        p.setBrush(bg)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(r, 9, 9)

        if selected:
            p.setBrush(QColor(ACC))
            p.drawRoundedRect(QRectF(r.left(), r.top() + 11, 3.5, r.height() - 22), 2, 2)

        # Avatar box
        av = QRectF(r.left() + 9, r.top() + 6, 44, 44)
        p.setBrush(QColor("#15171C"))
        p.drawRoundedRect(av, 7, 7)
        ico = idx.data(Qt.ItemDataRole.DecorationRole)
        if ico:
            clip = QPainterPath()
            clip.addRoundedRect(av, 7, 7)
            p.save()
            p.setClipPath(clip)
            ico.paint(p, av.toRect(), Qt.AlignmentFlag.AlignCenter)
            p.restore()

        # Title & Subtitle
        title = str(idx.data(Qt.ItemDataRole.DisplayRole) or "")
        sub = str(idx.data(ROLE_SUBTITLE) or "")

        tx = int(av.right() + 10)
        tw = max(20, int(r.right() - tx - 8))

        title_font = QFont(opt.font)
        title_font.setWeight(QFont.Weight.DemiBold)
        p.setFont(title_font)
        p.setPen(QColor("#F3F4F8" if selected else "#E4E6F0"))
        p.drawText(
            QRect(tx, int(r.top() + 9), tw, 20),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            opt.fontMetrics.elidedText(title, Qt.TextElideMode.ElideRight, tw),
        )

        sub_font = QFont(opt.font)
        sub_font.setPointSizeF(max(8.5, opt.font.pointSizeF() - 1.2))
        p.setFont(sub_font)
        p.setPen(QColor("#A5B4FC" if selected else "#8B90A3"))
        p.drawText(
            QRect(tx, int(r.top() + 30), tw, 18),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            p.fontMetrics().elidedText(sub, Qt.TextElideMode.ElideRight, tw),
        )
        p.restore()


class TileDelegate(QStyledItemDelegate):
    """IconMode card grid delegate: accent stroke when selected, hides raw hash strings."""

    def sizeHint(self, opt, index) -> QSize:
        return self.parent().gridSize()

    def paint(self, p: QPainter, opt, idx) -> None:
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        r = QRectF(opt.rect).adjusted(3.5, 3.5, -3.5, -3.5)
        checked = bool(idx.data(ROLE_CHECKED))
        hide_label = bool(idx.data(ROLE_HIDE_LABEL))
        hover = bool(opt.state & QStyle.StateFlag.State_MouseOver)

        fill = (
            QColor("#282A3E")
            if checked
            else QColor("#292D37")
            if hover
            else QColor(BG_CARD)
        )
        p.setBrush(fill)
        if checked:
            p.setPen(QPen(QColor(ACC), 2.0))
        elif hover:
            p.setPen(QPen(QColor("#3E4354"), 1.2))
        else:
            p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(r, 10, 10)

        bottom_pad = 7 if hide_label else 24
        art_rect = r.adjusted(6, 6, -6, -bottom_pad).toRect()
        ico = idx.data(Qt.ItemDataRole.DecorationRole)
        if ico:
            ico.paint(p, art_rect, Qt.AlignmentFlag.AlignCenter)

        if checked:
            badge_r = QRectF(r.right() - 20, r.top() + 5, 15, 15)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(ACC))
            p.drawEllipse(badge_r)
            pen = QPen(QColor("#FFFFFF"), 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            cx, cy = badge_r.x(), badge_r.y()
            check_path = QPainterPath()
            check_path.moveTo(cx + 3.8, cy + 7.8)
            check_path.lineTo(cx + 6.5, cy + 10.5)
            check_path.lineTo(cx + 11.4, cy + 4.8)
            p.drawPath(check_path)

        if not hide_label:
            text = str(idx.data(Qt.ItemDataRole.DisplayRole) or "")
            if text:
                f = QFont(opt.font)
                f.setPointSizeF(max(8.5, opt.font.pointSizeF() - 0.8))
                p.setFont(f)
                p.setPen(QColor("#ECEEF6" if checked else "#B2B6C6"))
                t_rect = r.adjusted(5, r.height() - 22, -5, -3).toRect()
                p.drawText(
                    t_rect,
                    Qt.AlignmentFlag.AlignCenter,
                    p.fontMetrics().elidedText(
                        text, Qt.TextElideMode.ElideRight, t_rect.width()
                    ),
                )
        p.restore()


class TileGrid(QListWidget):
    """Responsive IconMode thumbnail card grid (3-column expressions, large outfit cards)."""

    def __init__(self):
        super().__init__()
        self.columns = 3
        self.tall_cards = False
        self.hide_labels = False
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setMovement(QListView.Movement.Static)
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setSelectionMode(QListView.SelectionMode.NoSelection)
        self.setMouseTracking(True)
        self.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setItemDelegate(TileDelegate(self))
        self.setUniformItemSizes(True)
        self.setGridSize(QSize(96, 112))
        self.setObjectName("tiles")

    def configure_mode(self, *, expression_mode: bool, hide_labels: bool) -> None:
        self.columns = 3 if expression_mode else 2
        self.tall_cards = not expression_mode
        self.hide_labels = hide_labels
        self.arrange()

    def viewportEvent(self, e) -> bool:
        if e.type() == QEvent.Type.Resize:
            QTimer.singleShot(0, self.arrange)
        return super().viewportEvent(e)

    def arrange(self) -> None:
        gutter = self.verticalScrollBar().sizeHint().width() + 4
        avail = max(120, self.maximumViewportSize().width() - gutter)
        cols = max(1, self.columns)
        w = max(56, avail // cols)
        label_extra = 2 if self.hide_labels else 18
        h = round(w * 1.24) + label_extra if self.tall_cards else w + label_extra
        target_grid = QSize(w, h)
        target_icon = QSize(max(24, w - 16), max(24, h - (16 if self.hide_labels else 32)))
        if self.gridSize() != target_grid or self.iconSize() != target_icon:
            self.setIconSize(target_icon)
            self.setGridSize(target_grid)


STYLE = """
* {
    font-family: "Segoe UI", "Microsoft YaHei UI", sans-serif;
    font-size: 13px;
    color: #ECEEF5;
}
QWidget {
    background: transparent;
}
QMainWindow, QWidget#shell, QStackedWidget {
    background: #111215;
}
QDialog {
    background: #181A1F;
}
QFrame#side, QFrame#top, QFrame#status {
    background: #181A1F;
}
QFrame#card, QFrame#confirm {
    background: #22252C;
    border-radius: 12px;
}
QFrame#card QLineEdit, QFrame#card QSpinBox, QFrame#card QComboBox,
QFrame#confirm QLineEdit, QFrame#confirm QSpinBox, QFrame#confirm QComboBox {
    background: #16181D;
}
QFrame#card QPushButton#secondary, QFrame#confirm QPushButton#secondary {
    background: #2C303C;
}
QFrame#card QPushButton#secondary:hover, QFrame#confirm QPushButton#secondary:hover {
    background: #363B4A;
}
QFrame#drop {
    background: #181A1F;
    border: 1.5px dashed #383D4E;
    border-radius: 16px;
}
QFrame#drop:hover {
    background: #1C1F27;
    border: 1.5px dashed #555B78;
}
QFrame#drop[over="true"] {
    background: #202336;
    border: 2px dashed #6366F1;
}
QLabel#brand {
    font-size: 18px;
    font-weight: 700;
    letter-spacing: -0.4px;
    color: #F5F6FA;
}
QLabel#hero {
    font-size: 25px;
    font-weight: 700;
    color: #F4F5FA;
}
QLabel#section {
    font-size: 15px;
    font-weight: 650;
    color: #F1F2F8;
}
QLabel#cardTitle {
    font-size: 13px;
    font-weight: 650;
    color: #E2E5F0;
}
QLabel#muted, QLabel#dim {
    color: #9499AD;
}
QLabel#eyebrow {
    color: #818CF8;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 2px;
}
QLabel#badge {
    color: #C7D2FE;
    background: #282B3E;
    border-radius: 6px;
    padding: 2px 8px;
    font-size: 12px;
    font-weight: 600;
}
QLabel#badge[state="ok"] {
    color: #A5B4FC;
    background: #252842;
}
QLabel#badge[state="warn"] {
    color: #FCD34D;
    background: #352E22;
}

/* Buttons */
QPushButton {
    border: 0;
    border-radius: 8px;
    padding: 7px 13px;
    background: #22252C;
    color: #E6E8F2;
    font-weight: 500;
}
QPushButton:hover {
    background: #2C303B;
    color: #FFFFFF;
}
QPushButton:pressed {
    background: #343947;
}
QPushButton:disabled {
    background: #1C1E24;
    color: #5E6272;
}

QPushButton#primary {
    background: #6366F1;
    color: #FFFFFF;
    font-weight: 650;
    padding: 9px 16px;
}
QPushButton#primary:hover {
    background: #7477FF;
}
QPushButton#primary:pressed {
    background: #5254DB;
}
QPushButton#primary:disabled {
    background: #2D2F45;
    color: #787B94;
}

QPushButton#quiet, QPushButton#compactQuiet {
    background: #1E2128;
    color: #C4C8D8;
    padding: 6px 11px;
    border-radius: 7px;
}
QPushButton#compactQuiet {
    padding: 6px 8px;
}
QPushButton#quiet:hover, QPushButton#compactQuiet:hover {
    background: #2A2E39;
    color: #F2F3F9;
}
QPushButton#quiet:pressed, QPushButton#compactQuiet:pressed {
    background: #323746;
}
QPushButton#quiet:disabled, QPushButton#compactQuiet:disabled {
    background: transparent;
    color: #585C6B;
}

QFrame#modeSwitch {
    background: #22252C;
    border-radius: 8px;
}
QPushButton#modeBtn {
    background: transparent;
    color: #9FA4B8;
    padding: 4px 12px;
    border-radius: 6px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton#modeBtn:hover {
    color: #ECEEF5;
}
QPushButton#modeBtn[active="true"] {
    background: #6366F1;
    color: #FFFFFF;
}

QPushButton#statusBtn {
    background: transparent;
    color: #AEB3C6;
    padding: 2px 8px;
    border-radius: 5px;
    font-size: 12px;
}
QPushButton#statusBtn:hover {
    background: #262A34;
    color: #F0F1F7;
}
QPushButton#statusAccent {
    background: #2B2E4A;
    color: #C7D2FE;
    padding: 2px 9px;
    border-radius: 5px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton#statusAccent:hover {
    background: #6366F1;
    color: #FFFFFF;
}

QPushButton#capsuleBtn {
    background: rgba(255, 255, 255, 16);
    color: #E4E6F2;
    padding: 3px 9px;
    border-radius: 10px;
    font-size: 12px;
}
QPushButton#capsuleBtn:hover {
    background: rgba(99, 102, 241, 180);
    color: #FFFFFF;
}

QToolButton {
    border: 0;
    background: transparent;
    border-radius: 7px;
    padding: 5px;
}
QToolButton:hover {
    background: #262A34;
}
QToolButton:pressed {
    background: #303543;
}
QToolButton#closeBtn:hover {
    background: #DC2626;
}
QToolButton#capsuleIcon {
    padding: 3px;
    border-radius: 9px;
}
QToolButton#capsuleIcon:hover {
    background: rgba(255, 255, 255, 28);
}

/* Checkboxes */
QCheckBox {
    spacing: 8px;
    color: #DDE0EC;
    padding: 2px 0px;
}
QCheckBox:hover {
    color: #FFFFFF;
}
QCheckBox:disabled {
    color: #65697A;
}
QCheckBox::indicator {
    width: 17px;
    height: 17px;
}

/* Inputs & Pickers */
QLineEdit, QSpinBox, QComboBox {
    background: #22252C;
    border: 0;
    border-radius: 8px;
    padding: 7px 10px;
    color: #ECEEF5;
    selection-background-color: #6366F1;
}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus {
    background: #272B35;
}
QComboBox::drop-down {
    border: 0;
    width: 24px;
}
QComboBox QAbstractItemView, QMenu {
    background: #22252C;
    border: 0;
    border-radius: 8px;
    padding: 5px;
    selection-background-color: #353852;
}
QMenu::item {
    padding: 7px 16px;
    border-radius: 5px;
}
QMenu::item:selected {
    background: #32364E;
    color: #FFFFFF;
}
QFrame#posePopup {
    background: #22252C;
    border-radius: 10px;
}
QFrame#posePopup QListView {
    background: transparent;
    border: 0;
    outline: 0;
}
QFrame#posePopup QListView::item {
    padding: 6px 9px;
    border-radius: 6px;
}
QFrame#posePopup QListView::item:selected {
    background: #363958;
    color: #FFFFFF;
}
QFrame#posePopup QListView::item:hover:!selected {
    background: #2B2F3A;
}

/* Lists, Tabs, Scrollbars */
QListWidget, QTextEdit, QScrollArea, QGraphicsView {
    background: transparent;
    border: 0;
    outline: 0;
}
QTextEdit#logDrawer {
    background: #14161B;
    padding: 6px 12px;
    font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI", monospace;
    font-size: 12px;
}
QScrollBar:vertical {
    background: transparent;
    width: 6px;
    margin: 2px 0;
}
QScrollBar::handle:vertical {
    background: #363A47;
    border-radius: 3px;
    min-height: 28px;
}
QScrollBar::handle:vertical:hover {
    background: #4E5368;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
QScrollBar:horizontal {
    height: 0;
}

QTabBar::tab {
    background: #22252C;
    color: #9FA4B8;
    border: 0;
    padding: 6px 12px;
    border-radius: 7px;
    margin-right: 5px;
    font-weight: 500;
}
QTabBar::tab:hover:!selected {
    background: #2A2E38;
    color: #E2E5F0;
}
QTabBar::tab:selected {
    background: #6366F1;
    color: #FFFFFF;
    font-weight: 650;
}

/* Floating Canvas Capsule & Progress */
QFrame#capsule {
    background: rgba(24, 26, 31, 218);
    border-radius: 17px;
}
QLabel#zoom {
    font-size: 12px;
    font-weight: 650;
    color: #ECEEF5;
}
QProgressBar {
    background: #262934;
    border: 0;
    border-radius: 2px;
}
QProgressBar::chunk {
    background: #6366F1;
    border-radius: 2px;
}
QToolTip {
    background: #22252C;
    color: #F1F2F8;
    border: 0;
    border-radius: 6px;
    padding: 6px 8px;
}
"""

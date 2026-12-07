"""
ExitDialog - the launcher's confirmation card: a rounded white card with a blue accent bar, a round icon with a small store
badge, a title, a calm message and two buttons (Cancel / confirm). Drawn with QPainter, so it needs no image files and stays
sharp on any screen scaling.

*kind* picks the icon: "exit" (default, the Exit Application question), "download", "update" or "reinstall".
exec() returns QDialog.Accepted for the confirm button and QDialog.Rejected for Cancel, the X, or Esc.
"""

from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QDialog, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget)

BLUE = QColor("#2563eb")

# Colours per kind: (glyph, halo, tile, bar start/end, button, button hover). Exit is red - it ends the session - the rest are blue.
_BLUE_THEME = ("#2563eb", "#f1f6ff", "#e4eeff", "#2563eb", "#6366f1", "#2563eb", "#1d4ed8")
_RED_THEME = ("#dc2626", "#fff1f1", "#fee2e2", "#dc2626", "#f97316", "#dc2626", "#b91c1c")
_THEMES = {"exit": _RED_THEME}


class _ExitIcon(QWidget):
    """Soft blue halo, a rounded tile with the glyph for *kind*, and a small white store badge in its corner."""

    def __init__(self, parent=None, kind="exit"):
        super().__init__(parent)
        self._kind = kind
        self._theme = _THEMES.get(kind, _BLUE_THEME)
        self.setFixedSize(84, 84)

    def _glyph(self, p):
        """The picture inside the tile (drawn on the 112 grid, in the current blue pen)."""
        k = self._kind
        if k == "download":                                             # arrow down into a tray
            p.drawLine(QPointF(56, 30), QPointF(56, 62))
            p.drawLine(QPointF(44, 51), QPointF(56, 63))
            p.drawLine(QPointF(68, 51), QPointF(56, 63))
            tray = QPainterPath()
            tray.moveTo(33, 66); tray.lineTo(33, 76); tray.lineTo(79, 76); tray.lineTo(79, 66)
            p.drawPath(tray)
        elif k == "update":                                             # arrow up inside a ring
            p.drawEllipse(QRectF(31, 31, 50, 50))
            p.drawLine(QPointF(56, 68), QPointF(56, 44))
            p.drawLine(QPointF(46, 53), QPointF(56, 43))
            p.drawLine(QPointF(66, 53), QPointF(56, 43))
        elif k == "reinstall":                                          # a circular arrow
            p.drawArc(QRectF(33, 33, 46, 46), 40 * 16, 270 * 16)
            p.drawLine(QPointF(70, 35), QPointF(72, 47))                # arrow head at the arc's end
            p.drawLine(QPointF(70, 35), QPointF(58, 38))
        else:                                                           # exit: door + arrow
            door = QPainterPath()
            door.moveTo(46, 34); door.lineTo(38, 34); door.quadTo(31, 34, 31, 41)
            door.lineTo(31, 71); door.quadTo(31, 78, 38, 78); door.lineTo(46, 78)
            p.drawPath(door)
            p.drawLine(QPointF(50, 56), QPointF(79, 56))
            p.drawLine(QPointF(70, 46), QPointF(80, 56))
            p.drawLine(QPointF(70, 66), QPointF(80, 56))

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(0.75, 0.75)                                             # drawn on a 112 grid
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self._theme[1]))                              # outer halo
        p.drawRoundedRect(QRectF(0, 0, 112, 112), 34, 34)
        p.setBrush(QColor(self._theme[2]))                              # tile
        p.drawRoundedRect(QRectF(12, 12, 88, 88), 26, 26)

        p.setPen(QPen(QColor(self._theme[0]), 5.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        self._glyph(p)

        p.setPen(QPen(QColor("#e5e7eb"), 1.2))                          # store badge
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QRectF(72, 72, 34, 34))
        p.setPen(QPen(QColor("#1f2937"), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(81, 87, 16, 10), 1.5, 1.5)             # shop body
        p.drawLine(QPointF(79.5, 82.5), QPointF(98.5, 82.5))            # awning
        p.drawLine(QPointF(81, 82.5), QPointF(81, 87))
        p.drawLine(QPointF(97, 82.5), QPointF(97, 87))
        p.drawRect(QRectF(87, 91, 4, 6))                                # door
        p.end()


class _Card(QWidget):
    """The white rounded card with the blue accent bar along its top edge (clipped to the rounded corners)."""
    RADIUS = 20

    def __init__(self, parent=None, theme=_BLUE_THEME):
        super().__init__(parent)
        self._theme = theme

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(rect, self.RADIUS, self.RADIUS)
        p.setClipPath(clip)
        p.fillRect(rect, QColor("#ffffff"))
        grad = QLinearGradient(rect.left(), 0, rect.right(), 0)
        grad.setColorAt(0.0, QColor(self._theme[3])); grad.setColorAt(0.55, QColor(self._theme[4])); grad.setColorAt(1.0, QColor(self._theme[3]))
        p.fillRect(QRectF(rect.left(), rect.top(), rect.width(), 5), grad)
        p.end()


class ExitDialog(QDialog):
    def __init__(self, parent: Optional[QWidget] = None, title="Exit Application",
                 message="Are you sure you want to exit? Any unsaved session changes will be safely synced before closing.",
                 confirm_text="Yes, Exit", cancel_text="Cancel", kind="exit"):
        super().__init__(parent)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setModal(True)

        theme = _THEMES.get(kind, _BLUE_THEME)
        self._card = _Card(self, theme)
        shadow = QGraphicsDropShadowEffect(self._card)
        shadow.setBlurRadius(40); shadow.setOffset(0, 8); shadow.setColor(QColor(15, 23, 42, 90))
        self._card.setGraphicsEffect(shadow)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 26)
        outer.addWidget(self._card)

        close = QPushButton("✕", self._card)                      # the small X, top right
        close.setObjectName("exitX")
        close.setCursor(Qt.PointingHandCursor)
        close.setFixedSize(26, 26)
        close.setStyleSheet("QPushButton#exitX { border: none; background: transparent; color: #94a3b8; font-size: 18px; }"
                            "QPushButton#exitX:hover { color: #475569; background: #f1f5f9; border-radius: 16px; }")
        close.clicked.connect(self.reject)
        self._close = close

        title_label = QLabel(title)
        title_label.setAlignment(Qt.AlignCenter)
        title_label.setStyleSheet("font-size: 19px; font-weight: 800; color: #0f172a; background: transparent;")
        text = QLabel(message)
        text.setAlignment(Qt.AlignCenter)
        text.setWordWrap(True)
        text.setStyleSheet("font-size: 12px; color: #64748b; background: transparent;")

        cancel = QPushButton(cancel_text)
        cancel.setCursor(Qt.PointingHandCursor)
        cancel.setFixedHeight(40)
        cancel.setStyleSheet("QPushButton { background: #f1f5f9; color: #334155; border: none; border-radius: 12px;"
                             " font-size: 13px; font-weight: 600; } QPushButton:hover { background: #e2e8f0; }")
        cancel.clicked.connect(self.reject)
        confirm = QPushButton(confirm_text)
        confirm.setCursor(Qt.PointingHandCursor)
        confirm.setFixedHeight(40)
        confirm.setStyleSheet(f"QPushButton {{ background: {theme[5]}; color: #ffffff; border: none; border-radius: 12px;"
                              f" font-size: 13px; font-weight: 700; }} QPushButton:hover {{ background: {theme[6]}; }}")
        confirm.clicked.connect(self.accept)
        cancel.setDefault(True)                                         # Enter = the safe choice
        cancel.setAutoDefault(True)

        buttons = QHBoxLayout()
        buttons.setSpacing(12)
        buttons.addWidget(cancel, 1)
        buttons.addWidget(confirm, 1)

        lay = QVBoxLayout(self._card)
        lay.setContentsMargins(26, 30, 26, 24)
        lay.setSpacing(0)
        lay.addWidget(_ExitIcon(kind=kind), 0, Qt.AlignHCenter)
        lay.addSpacing(14)
        lay.addWidget(title_label)
        lay.addSpacing(8)
        lay.addWidget(text)
        lay.addSpacing(22)
        lay.addLayout(buttons)

        self.setFixedWidth(370)
        self.layout().activate()
        self.setFixedHeight(self.layout().totalHeightForWidth(370))
        self._cancel = cancel

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._close.move(self._card.width() - self._close.width() - 14, 12)

    def showEvent(self, event):
        super().showEvent(event)
        parent = self.parentWidget()
        if parent is not None:                                          # centre over the launcher window
            c = parent.frameGeometry().center()
            self.move(c.x() - self.width() // 2, c.y() - self.height() // 2)
        self._cancel.setFocus()

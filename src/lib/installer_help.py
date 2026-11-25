"""
InstallerHelpCard - a small card in the corner of the screen while Windows Installer is working for the app.

The installer's own window (the setup wizard, a "Files in use" box) or a permission (UAC) prompt can open BEHIND other
windows, and then nobody can answer it - the installation looks frozen. Windows only lets a program raise another window
when the user has just interacted with that program, so the app cannot always do it by itself. This card gives the user
that interaction: one click on "Show installer window" raises the installer (or flashes it on the taskbar).
"""

import time
from typing import Optional

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget)

from . import msi_tools


class InstallerHelpCard(QWidget):
    def __init__(self, what: str, pid: int, host: Optional[QWidget] = None):
        super().__init__(None)
        self._pid = pid
        self._what = what
        self._t0 = time.monotonic()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)

        card = QFrame(self)
        card.setObjectName("card")
        card.setStyleSheet("QFrame#card { background: white; border: 1px solid #e5e7eb; border-radius: 14px; }")
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(24); shadow.setOffset(0, 3); shadow.setColor(Qt.black)
        card.setGraphicsEffect(shadow)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.addWidget(card)

        self._title = QLabel(what)
        self._title.setStyleSheet("font-size: 15px; font-weight: bold; color: #111827; background: transparent;")
        self._elapsed = QLabel("")
        self._elapsed.setStyleSheet("font-size: 12px; color: #6b7280; background: transparent;")
        self._note = QLabel("The Windows installer is running. If you cannot see its window, or a permission (UAC) "
                            "prompt is waiting for you, click the button.")
        self._note.setWordWrap(True)
        self._note.setStyleSheet("font-size: 12px; color: #374151; background: transparent;")
        self._note.setFixedWidth(340)
        self._note.ensurePolished()
        self._note.setFixedHeight(self._note.fontMetrics().lineSpacing() * 4 + 4)

        self._button = QPushButton("Show installer window")
        self._button.setCursor(Qt.PointingHandCursor)
        self._button.setFixedHeight(34)
        self._button.setStyleSheet("QPushButton { background: #4338ca; color: #ffffff; border: none; border-radius: 8px;"
                                   " font-size: 13px; font-weight: 600; padding: 0 16px; } QPushButton:hover { background: #3730a3; }")
        self._button.clicked.connect(self.show_installer)

        top = QHBoxLayout()
        top.addWidget(self._title, 1)
        top.addWidget(self._elapsed)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(8)
        lay.addLayout(top)
        lay.addWidget(self._note)
        lay.addWidget(self._button)

        self.setFixedWidth(396)
        self.layout().activate()
        self.setFixedSize(396, self.layout().totalHeightForWidth(396))

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._tick()
        self._place(host)

    def _place(self, host: Optional[QWidget]) -> None:
        """Bottom-right corner of the screen the launcher is on: out of the installer's way."""
        try:
            screen = host.screen() if host is not None else self.screen()
        except Exception:
            screen = self.screen()
        geo = screen.availableGeometry()
        self.move(geo.right() - self.width() - 12, geo.bottom() - self.height() - 12)

    def _tick(self) -> None:
        self._elapsed.setText(f"{int(time.monotonic() - self._t0)} s")

    def show_installer(self) -> bool:
        """The user clicked: raise the installer's window (a click gives this program the right to do so)."""
        found = msi_tools.bring_installer_forward(self._pid)
        self._note.setText("The installer window was brought to the front - answer it to continue." if found else
                           "No installer window is visible yet. It may be waiting for a permission (UAC) prompt - look "
                           "for a flashing icon on the taskbar - or still starting. Click again in a moment.")
        return found

    def popup(self) -> None:
        self.show()
        self.raise_()

    def finish(self) -> None:
        self._timer.stop()
        self.close()
        self.deleteLater()

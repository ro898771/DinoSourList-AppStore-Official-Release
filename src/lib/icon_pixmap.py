"""
Card icons at the screen's real resolution.

A card icon is shown 90 "logical" pixels wide. On a display set to 125-250 % Windows needs 110-225 REAL pixels for that, but the
icon was shrunk to 90 and then stretched back up by Windows - soft, and worst for artwork with fine detail (small text, thin
lines). fit_icon() shrinks the picture straight to the real size with Qt's smooth filter and says which pixel ratio it is
for, so it is drawn 1:1.
"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap


def fit_icon(pixmap: QPixmap, logical_px: int, dpr: float) -> QPixmap:
    if pixmap is None or pixmap.isNull():
        return pixmap
    dpr = dpr if dpr and dpr > 0 else 1.0
    device_px = max(1, round(logical_px * dpr))
    out = pixmap.scaled(device_px, device_px, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    out.setDevicePixelRatio(dpr)
    return out


from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QLabel


class IconLabel(QLabel):
    """A QLabel for a card icon. It keeps the full-size picture and draws it at the REAL pixel size of the screen it is on.
    A hidden widget cannot know that yet (it reports the main screen's scaling), so the picture is fitted again as soon as
    the card is shown, and again if the window is dragged to a screen with a different scaling."""

    def __init__(self, logical_px: int = 90):
        super().__init__()
        self._logical = logical_px
        self._source = None
        self._dpr = 0.0
        self._pending = False

    def set_icon(self, pixmap: QPixmap) -> None:
        self._source = pixmap
        self._refit()

    def _refit(self) -> None:
        self._pending = False
        if self._source is None or self._source.isNull():
            return
        self._dpr = self.devicePixelRatioF()
        self.setPixmap(fit_icon(self._source, self._logical, self._dpr))

    def _check(self) -> None:
        if self._source is not None and not self._pending and abs(self.devicePixelRatioF() - self._dpr) > 0.01:
            self._pending = True
            QTimer.singleShot(0, self._refit)

    def showEvent(self, event):
        super().showEvent(event)
        self._check()

    def paintEvent(self, event):
        self._check()
        super().paintEvent(event)

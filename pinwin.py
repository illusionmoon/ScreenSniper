# -*- coding: utf-8 -*-
"""Pin 图：把截图钉在桌面最上层（Snipaste / ScreenSniper 的贴图功能）。

  * 永远置顶（WindowStaysOnTopHint），无边框、不占任务栏
  * 拖拽移动、滚轮缩放、双击关闭、右键菜单（复制 / 另存为 / 关闭 / 复位）
  * 关闭时发 closed 信号，宿主把引用摘掉，避免野指针
"""
from __future__ import annotations

import os
from datetime import datetime

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QCursor, QPixmap
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QLabel, QMenu, QMessageBox, QPushButton,
    QWidget,
)


class PinWindow(QWidget):
    """一张钉在桌面上的截图。"""

    closed = Signal(object)          # 参数是自己，方便宿主从列表里摘除

    def __init__(self, pixmap: QPixmap, parent: QWidget = None) -> None:
        super().__init__(
            parent,
            Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.Tool)
        self._orig = QPixmap(pixmap)
        self._scale = 1.0
        self._drag_off: QPoint = QPoint()
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.setWindowTitle("ScreenSniper · 钉图")
        self.setToolTip("拖动=移动　滚轮=缩放　双击/右键=关闭")

        self._label = QLabel(self)
        self._label.setScaledContents(True)
        self._label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._label.setStyleSheet("background:#ffffff;")

        self._btn = QPushButton("✕", self)
        self._btn.setFixedSize(22, 22)
        self._btn.setCursor(Qt.ArrowCursor)
        self._btn.setStyleSheet(
            "QPushButton{background:rgba(0,0,0,150);color:#fff;"
            "border:none;border-radius:11px;font:12px 'Microsoft YaHei';}"
            "QPushButton:hover{background:#c0392b;}")
        self._btn.setToolTip("关闭贴图")
        self._btn.clicked.connect(self.close)

        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._popup)

        self._apply_scale(center=True)

    # ---- 尺寸 / 缩放 ------------------------------------------------- #
    def _max_size(self):
        scr = self.screen() or QApplication.primaryScreen()
        g = scr.availableGeometry() if scr else None
        return (g.width(), g.height()) if g else (1600, 900)

    def _apply_scale(self, center: bool = False) -> None:
        if self._orig.isNull():
            return
        mw, mh = self._max_size()
        w = int(self._orig.width() * self._scale)
        h = int(self._orig.height() * self._scale)
        # 首次显示时若超出屏幕，缩到能放下
        if center and (w > mw - 40 or h > mh - 40):
            z = min((mw - 40) / max(1, w), (mh - 40) / max(1, h))
            self._scale = max(0.1, self._scale * z)
            w = int(self._orig.width() * self._scale)
            h = int(self._orig.height() * self._scale)
        pm = self._orig.scaled(w, h, Qt.KeepAspectRatio,
                               Qt.SmoothTransformation)
        self.resize(pm.size())
        self._label.setGeometry(0, 0, pm.width(), pm.height())
        self._label.setPixmap(pm)
        self._btn.move(pm.width() - 24, 2)
        self._btn.raise_()
        if center:
            mw, mh = self._max_size()
            scr = self.screen() or QApplication.primaryScreen()
            g = scr.availableGeometry() if scr else None
            ox = g.x() if g else 0
            oy = g.y() if g else 0
            self.move(ox + (mw - pm.width()) // 2, oy + (mh - pm.height()) // 2)

    # ---- 鼠标 -------------------------------------------------------- #
    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self._drag_off = ev.globalPosition().toPoint() - self.pos()
            ev.accept()

    def mouseMoveEvent(self, ev):
        if self._drag_off.isNull():
            return
        self.move(ev.globalPosition().toPoint() - self._drag_off)
        ev.accept()

    def mouseReleaseEvent(self, ev):
        self._drag_off = QPoint()

    def mouseDoubleClickEvent(self, ev):
        self.close()

    def wheelEvent(self, ev):
        step = 1.12 if ev.angleDelta().y() > 0 else 1 / 1.12
        self._scale = min(4.0, max(0.15, self._scale * step))
        # 以鼠标为锚点太复杂，保持左上角，够用
        self._apply_scale()

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key_Escape, Qt.Key_W, Qt.Key_Q):
            self.close()
        elif ev.key() == Qt.Key_0:
            self._scale = 1.0
            self._apply_scale()

    # ---- 右键菜单 ---------------------------------------------------- #
    def _popup(self, pos):
        m = QMenu(self)
        a_copy = m.addAction("📋 复制")
        a_save = m.addAction("💾 另存为…")
        a_reset = m.addAction("⤢ 复位 100%")
        m.addSeparator()
        a_close = m.addAction("✕ 关闭贴图")
        act = m.exec(QCursor.pos())

        if act == a_copy:
            QApplication.clipboard().setPixmap(self._orig)
        elif act == a_save:
            d = os.path.expanduser("~\\Pictures")
            fn = ("ScreenSniper_pin_"
                  + datetime.now().strftime("%Y%m%d_%H%M%S") + ".png")
            path, _ = QFileDialog.getSaveFileName(
                self, "另存贴图为", os.path.join(d, fn), "PNG 图片 (*.png)")
            if path and not self._orig.save(path):
                QMessageBox.warning(self, "ScreenSniper", "保存失败")
        elif act == a_reset:
            self._scale = 1.0
            self._apply_scale()
        elif act == a_close:
            self.close()

    # ---- 关闭 -------------------------------------------------------- #
    def closeEvent(self, ev):
        self.closed.emit(self)
        ev.accept()

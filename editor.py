# -*- coding: utf-8 -*-
"""ScreenSniper 截图编辑器：在截图基础上做标记涂鸦（QQ / Snipaste 式）。

捕获到一帧截图后弹出本窗口，提供：
  * 工具：画笔 / 箭头 / 矩形 / 椭圆 / 文字
  * **马赛克 / 高斯模糊**：拖框选区，效果直接烤进像素（不是叠加层）
  * **隐水印**：设置里填文本，落盘时以 LSB 隐写进 PNG，肉眼看不见
  * **钉图**：把当前图钉在桌面最上层
  * 颜色、线宽可调，支持撤销 / 清空
  * 保存（写入默认目录）、另存为（QFileDialog 自选路径）、复制到剪贴板、取消
  * 渲染按**原始分辨率**输出（屏幕上可能缩放显示，落盘是原生像素）

形状统一以「原始图像坐标」存储，显示时乘 zoom、落盘时 zoom=1，保证一致。
撤销用「快照栈」：每次改动前压入 (底图, 形状列表)，撤销时整体回滚——
这样马赛克这种改像素的操作也能撤销。
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import (
    QColor, QFont, QPainter, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QApplication, QColorDialog, QFileDialog, QInputDialog, QLabel,
    QMainWindow, QPushButton, QSpinBox, QToolBar, QWidget,
)

from effects import HAS_PIL, PIL_ERROR, apply_to_region
import watermark


def _arrow_head(p: QPainter, x1: float, y1: float, x2: float, y2: float,
                size: float) -> None:
    """在 (x2,y2) 处画箭头（指向方向）。"""
    import math
    ang = math.atan2(y2 - y1, x2 - x1)
    a = math.radians(25)
    d = size
    p1x = x2 - d * math.cos(ang - a)
    p1y = y2 - d * math.sin(ang - a)
    p2x = x2 - d * math.cos(ang + a)
    p2y = y2 - d * math.sin(ang + a)
    p.drawLine(int(x2), int(y2), int(p1x), int(p1y))
    p.drawLine(int(x2), int(y2), int(p2x), int(p2y))


class _Canvas(QWidget):
    """绘制底板 + 已画形状 + 当前拖拽预览。"""

    def __init__(self, editor: "EditorWindow") -> None:
        super().__init__(editor)
        self._ed = editor
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)

    # ---- 坐标换算：显示坐标 <-> 原始图像坐标 ----------------------- #
    def _to_img(self, pos: QPoint) -> QPoint:
        z = self._ed._zoom
        return QPoint(int(pos.x() / z), int(pos.y() / z))

    # ---- 鼠标 -------------------------------------------------------- #
    def mousePressEvent(self, ev):
        ed = self._ed
        img = self._to_img(ev.pos())
        if ed._tool == "pen":
            ed._drawing = True
            ed._pen_points = [img]
        elif ed._tool in ("rect", "ellipse", "arrow", "mosaic", "blur"):
            ed._drawing = True
            ed._start = img
            ed._cur = img
        elif ed._tool == "text":
            txt, ok = QInputDialog.getText(self, "文字标注", "输入文字：")
            if ok and txt:
                ed._push_undo()
                ed._shapes.append({
                    "type": "text", "pos": img, "text": txt,
                    "color": ed._color.name(), "size": max(12, int(16 * ed._zoom)),
                })
                ed._refresh()
        self.update()

    def mouseMoveEvent(self, ev):
        ed = self._ed
        if not ed._drawing:
            return
        img = self._to_img(ev.pos())
        if ed._tool == "pen":
            ed._pen_points.append(img)
        else:
            ed._cur = img
        self.update()

    def mouseReleaseEvent(self, ev):
        ed = self._ed
        if not ed._drawing:
            return
        ed._drawing = False
        img = self._to_img(ev.pos())
        if ed._tool == "pen":
            if len(ed._pen_points) >= 2:
                ed._push_undo()
                ed._shapes.append({
                    "type": "pen", "points": list(ed._pen_points),
                    "color": ed._color.name(), "width": ed._width,
                })
            ed._pen_points = []
        elif ed._tool in ("rect", "ellipse"):
            r = QRect(ed._start, img).normalized()
            if r.width() >= 3 and r.height() >= 3:
                ed._push_undo()
                ed._shapes.append({
                    "type": ed._tool, "rect": r, "color": ed._color.name(),
                    "width": ed._width,
                })
        elif ed._tool == "arrow":
            if (img - ed._start).manhattanLength() >= 5:
                ed._push_undo()
                ed._shapes.append({
                    "type": "arrow", "p1": ed._start, "p2": img,
                    "color": ed._color.name(), "width": ed._width,
                })
        elif ed._tool in ("mosaic", "blur"):
            r = QRect(ed._start, img).normalized()
            if r.width() >= 3 and r.height() >= 3:
                if not HAS_PIL:
                    ed._toast("缺少 Pillow，无法使用马赛克/模糊：" + PIL_ERROR)
                else:
                    ed._push_undo()
                    ed._base = apply_to_region(
                        ed._base, r.x(), r.y(), r.width(), r.height(),
                        ed._tool, ed._strength)
                    ed._refresh()
        ed._start = QPoint()
        ed._cur = QPoint()
        self.update()

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_Escape:
            self._ed._on_cancel()
        elif ev.key() in (Qt.Key_Enter, Qt.Key_Return):
            self._ed._on_save_default()

    # ---- 绘制 -------------------------------------------------------- #
    def paintEvent(self, ev):
        ed = self._ed
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        # 底板（缩放到画布）
        p.drawPixmap(self.rect(), ed._base)
        z = ed._zoom
        for s in ed._shapes:
            ed._draw_shape(p, s, z)
        # 当前拖拽预览
        if ed._drawing and ed._tool in ("rect", "ellipse", "arrow",
                                        "mosaic", "blur"):
            prev = ed._preview_shape()
            if prev:
                ed._draw_shape(p, prev, z)
        p.end()


class EditorWindow(QMainWindow):
    """截图标注编辑器。finished 在关闭时发出（保存/取消都算）。"""

    finished = Signal()
    pin_requested = Signal(QPixmap)

    def __init__(self, pixmap: QPixmap, config: Dict[str, Any],
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._base = QPixmap(pixmap)
        self._orig = QPixmap(pixmap)
        self._config = config
        self._shapes: List[Dict[str, Any]] = []
        # ⚠️ 不能叫 self._undo：那是撤销方法，实例属性会把方法覆盖掉
        self._undo_stack: List[Tuple[QPixmap, List[Dict[str, Any]]]] = []
        self._zoom = 1.0
        self._tool = "select"
        self._color = QColor(255, 0, 0)
        self._width = 3
        self._strength = 12
        self._drawing = False
        self._start = QPoint()
        self._cur = QPoint()
        self._pen_points: List[QPoint] = []

        self.setWindowTitle("ScreenSniper · 标注")
        self._build_toolbar()
        self._canvas = _Canvas(self)
        self.setCentralWidget(self._canvas)
        self._fit()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)

    # ---- 撤销栈（底图 + 形状整体快照）------------------------------ #
    def _push_undo(self) -> None:
        self._undo_stack.append((QPixmap(self._base), list(self._shapes)))
        if len(self._undo_stack) > 30:
            self._undo_stack.pop(0)

    def _undo(self):
        if not self._undo_stack:
            return
        pm, shapes = self._undo_stack.pop()
        self._base = pm
        self._shapes = shapes
        self._refresh()

    def _clear(self):
        if not self._shapes and not self._undo_stack:
            return
        self._push_undo()
        self._shapes = []
        self._base = QPixmap(self._orig)
        self._refresh()

    # ---- 工具栏 ------------------------------------------------------ #
    def _build_toolbar(self):
        tb = QToolBar("工具")
        tb.setMovable(False)
        self.addToolBar(tb)
        self._acts: Dict[str, Any] = {}

        def add(tool, label):
            act = tb.addAction(label)
            act.setCheckable(True)
            act.triggered.connect(lambda _=False, t=tool: self._set_tool(t))
            self._acts[tool] = act
            return act

        add("select", "➤ 选择")
        add("pen", "✏ 画笔")
        add("arrow", "↗ 箭头")
        add("rect", "▭ 矩形")
        add("ellipse", "◯ 椭圆")
        add("text", "T 文字")
        tb.addSeparator()
        add("mosaic", "▩ 马赛克")
        add("blur", "☁ 模糊")
        tb.addSeparator()

        # 颜色
        b_color = QPushButton("🎨 颜色")
        b_color.clicked.connect(self._pick_color)
        tb.addWidget(b_color)
        # 线宽
        self._wbox = QSpinBox()
        self._wbox.setRange(1, 30)
        self._wbox.setValue(self._width)
        self._wbox.setSuffix(" px")
        self._wbox.valueChanged.connect(lambda v: setattr(self, "_width", v))
        tb.addWidget(QLabel("线宽"))
        tb.addWidget(self._wbox)
        # 特效强度（马赛克=色块边长 / 模糊=高斯半径）
        self._sbox = QSpinBox()
        self._sbox.setRange(2, 60)
        self._sbox.setValue(self._strength)
        self._sbox.setToolTip("马赛克=色块边长(px)　模糊=高斯半径")
        self._sbox.valueChanged.connect(lambda v: setattr(self, "_strength", v))
        tb.addWidget(QLabel("强度"))
        tb.addWidget(self._sbox)
        tb.addSeparator()

        b_undo = tb.addAction("↶ 撤销")
        b_undo.triggered.connect(self._undo)
        b_clear = tb.addAction("🗑 清空")
        b_clear.triggered.connect(self._clear)
        tb.addSeparator()

        b_save = tb.addAction("💾 保存")
        b_save.triggered.connect(self._on_save_default)
        b_saveas = tb.addAction("📁 另存为")
        b_saveas.triggered.connect(self._on_save_as)
        b_copy = tb.addAction("📋 复制")
        b_copy.triggered.connect(self._on_copy)
        b_pin = tb.addAction("📌 钉住")
        b_pin.triggered.connect(self._on_pin)
        b_cancel = tb.addAction("✕ 取消")
        b_cancel.triggered.connect(self._on_cancel)

    def _set_tool(self, tool):
        self._tool = tool
        for t, act in self._acts.items():
            act.setChecked(t == tool)
        self._canvas.setCursor(
            Qt.ArrowCursor if tool == "select" else Qt.CrossCursor)

    def _pick_color(self):
        c = QColorDialog.getColor(self._color, self)
        if c.isValid():
            self._color = c

    # ---- 缩放适配 ---------------------------------------------------- #
    def _fit(self):
        screen = self.screen()
        sw = screen.geometry().width() if screen else 1920
        sh = screen.geometry().height() if screen else 1080
        bw, bh = self._base.width(), self._base.height()
        if bw <= 0 or bh <= 0:
            return
        # 留出工具栏/边距
        z = min(1.0, (sw - 40) / bw, (sh - 90) / bh)
        self._zoom = z
        self._canvas.setFixedSize(int(bw * z), int(bh * z))
        self.adjustSize()

    def _refresh(self):
        self._canvas.update()

    # ---- 形状绘制（z=显示缩放；保存时传 1.0）----------------------- #
    def _draw_shape(self, p: QPainter, s: Dict[str, Any], z: float) -> None:
        t = s["type"]
        color = QColor(s.get("color", "#FF0000"))
        if t == "fxrect":
            pen = QPen(color, 2, Qt.DashLine)
            p.setPen(pen)
            r = s["rect"]
            p.drawRect(QRect(int(r.x() * z), int(r.y() * z),
                             int(r.width() * z), int(r.height() * z)))
            return
        if t == "pen":
            w = max(1, int(s.get("width", 3) * z))
            pen = QPen(color, w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            p.setPen(pen)
            pts = s["points"]
            for i in range(1, len(pts)):
                a = pts[i - 1]
                b = pts[i]
                p.drawLine(int(a.x() * z), int(a.y() * z),
                           int(b.x() * z), int(b.y() * z))
        elif t in ("rect", "ellipse"):
            w = max(1, int(s.get("width", 3) * z))
            pen = QPen(color, w)
            p.setPen(pen)
            r = s["rect"]
            rr = QRect(int(r.x() * z), int(r.y() * z),
                       int(r.width() * z), int(r.height() * z))
            if t == "rect":
                p.drawRect(rr)
            else:
                p.drawEllipse(rr)
        elif t == "arrow":
            w = max(1, int(s.get("width", 3) * z))
            pen = QPen(color, w, Qt.SolidLine, Qt.RoundCap)
            p.setPen(pen)
            a = s["p1"]
            b = s["p2"]
            p.drawLine(int(a.x() * z), int(a.y() * z),
                       int(b.x() * z), int(b.y() * z))
            _arrow_head(p, a.x() * z, a.y() * z, b.x() * z, b.y() * z,
                        max(8, w * 4))
        elif t == "text":
            f = QFont("Microsoft YaHei", int(s.get("size", 16) * z))
            p.setFont(f)
            p.setPen(color)
            pos = s["pos"]
            p.drawText(int(pos.x() * z), int(pos.y() * z), s["text"])

    def _preview_shape(self) -> Optional[Dict[str, Any]]:
        if self._tool in ("rect", "ellipse"):
            return {"type": self._tool,
                    "rect": QRect(self._start, self._cur).normalized(),
                    "color": self._color.name(), "width": self._width}
        if self._tool == "arrow":
            return {"type": "arrow", "p1": self._start, "p2": self._cur,
                    "color": self._color.name(), "width": self._width}
        if self._tool in ("mosaic", "blur"):
            return {"type": "fxrect",
                    "rect": QRect(self._start, self._cur).normalized(),
                    "color": self._color.name()}
        return None

    # ---- 水印文本 ---------------------------------------------------- #
    def _wm_text(self) -> str:
        if not self._config.get("wm_enabled"):
            return ""
        return (self._config.get("watermark") or "").strip()

    # ---- 渲染与保存 -------------------------------------------------- #
    def _render(self) -> QPixmap:
        pm = QPixmap(self._base)
        if pm.isNull():
            return pm
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        for s in self._shapes:
            self._draw_shape(p, s, 1.0)
        p.end()
        return pm

    def _save_to(self, path: str) -> str:
        """保存，返回**实际**落盘路径（带水印时会被改成 .png），失败返回 ""。"""
        pm = self._render()
        if pm.isNull() or pm.width() == 0:
            return ""
        real = watermark.save_pixmap(pm, path, self._wm_text())
        if real:
            self._config["last_dir"] = os.path.dirname(real)
        return real

    def _default_path(self) -> str:
        d = self._config.get("save_dir") or os.path.expanduser("~\\Pictures")
        os.makedirs(d, exist_ok=True)
        fmt = (self._config.get("format") or "png").lower()
        if fmt not in ("png", "jpg", "jpeg", "bmp"):
            fmt = "png"
        ext = "jpg" if fmt == "jpeg" else fmt
        fn = "ScreenSniper_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "." + ext
        return os.path.join(d, fn)

    def _on_save_default(self):
        real = self._save_to(self._default_path())
        if real:
            QApplication.clipboard().setPixmap(self._render())
            extra = "（含隐水印）" if self._wm_text() else ""
            self._toast(f"已保存并复制{extra}：{real}")
            self._close_ok()
        else:
            self._toast("保存失败")

    def _on_save_as(self):
        start = self._config.get("last_dir") or \
            self._config.get("save_dir") or os.path.expanduser("~\\Pictures")
        path, _ = QFileDialog.getSaveFileName(
            self, "另存为", start,
            "PNG 图片 (*.png);;JPG 图片 (*.jpg *.jpeg);;BMP 图片 (*.bmp)")
        if not path:
            return
        real = self._save_to(path)
        if real:
            QApplication.clipboard().setPixmap(self._render())
            self._toast(f"已另存为并复制：{real}")
            self._close_ok()
        else:
            self._toast("保存失败")

    def _on_copy(self):
        QApplication.clipboard().setPixmap(self._render())
        self._toast("已复制到剪贴板")

    def _on_pin(self):
        self.pin_requested.emit(self._render())

    def _on_cancel(self):
        self._close_ok()

    def _close_ok(self):
        self.close()

    def _toast(self, text: str):
        try:
            from PySide6.QtWidgets import QSystemTrayIcon
            tray = self.parent()
            while tray is not None:
                if isinstance(tray, QSystemTrayIcon):
                    tray.showMessage("ScreenSniper", text,
                                     QSystemTrayIcon.Information, 2500)
                    break
                tray = tray.parent()
        except Exception:
            pass
        print("[editor]", text)

    def closeEvent(self, ev):
        self.finished.emit()
        ev.accept()

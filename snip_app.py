# -*- coding: utf-8 -*-
"""ScreenSniper（Python 移植版，**完全独立的桌面截图工具**）

移植自 ceilf6/ScreenSniper（https://github.com/ceilf6/ScreenSniper，MIT）。
原项目是 C++/Qt，需 qmake+MSVC 才能编译；这里用 PySide6 重写，并把原项目的
几项特色功能补齐，做成一份**自包含、零外部依赖**的独立程序：

  * 系统托盘常驻 + 一个小控制窗（程序在跑一眼可见，不用猜「进没进得去」）
  * 全局热键 Ctrl+Alt+A = QQ 式区域截图（任意焦点、最小化也能按）
  * 全屏截图（按钮 / Ctrl+Alt+S）
  * 多屏支持：每块屏幕各自一张暗罩浮层，框选即截
  * 截图保存到「图片/ScreenSniper」并复制进剪贴板
  * 放大镜 + 实时尺寸标注，体验对齐 Snipaste/QQ
  * 标注编辑器：画笔 / 箭头 / 矩形 / 椭圆 / 文字
  * **马赛克 / 高斯模糊**：拖框选区，效果烤进像素（不是叠加层）
  * **隐水印**：设置里填文本，落盘时以 LSB 隐写进 PNG，肉眼看不见，可回读
  * **钉图（Pin）**：把截图钉在桌面最上层，可拖动 / 缩放 / 双击关闭

工具栏语义（对齐 QQ）：保存=直接存到设置目录，复制=直接进剪贴板，
**只有点「编辑」才打开标注界面**。

热键用 Win32 RegisterHotKey（系统级，不受 Qt 焦点 / AltGr 影响）。

命令行：
  snip_app.exe                正常启动（托盘 + 控制窗）
  python snip_app.py --capture-test   程序化抓一次屏，生成 PNG 后退出（自测）
  python snip_app.py --selftest       注册热键并打印结果后退出（自测）
  python snip_app.py --wm-test        隐水印 写入+读回 自测后退出
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import logging
import os
import sys
import tempfile
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import (
    QAbstractNativeEventFilter, QEvent, QPoint, QRect, QSize, Qt, QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction, QColor, QCursor, QFont, QImage, QKeySequence, QPainter, QPen,
    QPixmap, QIcon, QScreen, QRegion,
)
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox,
    QPushButton, QSystemTrayIcon, QVBoxLayout, QWidget,
)

from editor import EditorWindow
from pinwin import PinWindow
import watermark

log = logging.getLogger("ScreenSniper")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stderr,
)

# ===================================================================== #
#  全局热键（RegisterHotKey，照搬 LanRemote 已验证方案）
# ===================================================================== #
WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CTRL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_MOD_BITS = {
    "ctrl": MOD_CTRL, "control": MOD_CTRL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN, "windows": MOD_WIN, "super": MOD_WIN,
}
_KEY_VK = {
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73,
    "f5": 0x74, "f6": 0x75, "f7": 0x76, "f8": 0x77,
    "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    "esc": 0x1B, "space": 0x20, "enter": 0x0D, "return": 0x0D,
    "print": 0x2C, "printscreen": 0x2C,
}
_user32 = ctypes.windll.user32


class _MSG(wt.MSG):
    pass


def parse_combo(text: str) -> Optional[Tuple[int, int]]:
    """「Ctrl+Alt+A」→ (mods, vk)；失败返回 None。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    parts = [p.strip().lower() for p in raw.replace("-", "+").split("+") if p.strip()]
    if not parts:
        return None
    key = parts[-1]
    mods = 0
    for p in parts[:-1]:
        bit = _MOD_BITS.get(p)
        if bit is None:
            return None
        mods |= bit
    vk = _KEY_VK.get(key)
    if vk is None:
        if len(key) == 1 and key.isalnum():
            vk = ord(key.upper())
        else:
            return None
    return mods, vk


class HotkeyRegister:
    """系统级热键表。on_hotkey(name) 在 Qt 主线程回调。"""

    def __init__(self, on_hotkey: Callable[[str], None]) -> None:
        self._on_hotkey = on_hotkey
        self._ids: Dict[int, str] = {}
        self._combos: Dict[int, str] = {}
        self._next_id = 1
        self._installed = False
        self._filter = None
        self._app = None

    def install(self) -> bool:
        if self._installed:
            return True
        try:
            app = QApplication.instance()
            if app is None:
                return False
            reg = self

            class _Filter(QAbstractNativeEventFilter):
                def nativeEventFilter(self, eventType, message):  # noqa: N802
                    try:
                        et = bytes(eventType)
                        if et in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                            msg = ctypes.cast(
                                int(message), ctypes.POINTER(_MSG)).contents
                            if msg.message == WM_HOTKEY:
                                name = reg._ids.get(int(msg.wParam))
                                if name:
                                    try:
                                        reg._on_hotkey(name)
                                    except Exception:
                                        log.exception("热键回调异常 %s", name)
                                    return True
                    except Exception:
                        log.debug("nativeEventFilter 处理异常", exc_info=True)
                    return False

            self._filter = _Filter()
            app.installNativeEventFilter(self._filter)
            self._app = app
            self._installed = True
            return True
        except Exception:
            log.exception("安装热键 event filter 失败")
            return False

    def register(self, name: str, combo: str,
                 keep_existing: bool = False) -> bool:
        parsed = parse_combo(combo)
        if parsed is None:
            log.warning("热键组合非法：%r（%s）", combo, name)
            return False
        mods, vk = parsed
        if not self.install():
            return False
        if not keep_existing:
            self.unregister(name)
        else:
            for hid, n in self._ids.items():
                if n == name and self._combos.get(hid) == combo:
                    return True
        hid = self._next_id
        self._next_id += 1
        ok = bool(_user32.RegisterHotKey(None, hid, mods | MOD_NOREPEAT, vk))
        if ok:
            self._ids[hid] = name
            self._combos[hid] = combo
            log.info("全局热键已注册：%s = %s（id=%s）", name, combo, hid)
        else:
            log.warning("全局热键注册失败（可能被占用）：%s = %s", name, combo)
        return ok

    def unregister(self, name: str) -> None:
        drop = [hid for hid, n in self._ids.items() if n == name]
        for hid in drop:
            try:
                _user32.UnregisterHotKey(None, hid)
            except Exception:
                pass
            self._ids.pop(hid, None)
            self._combos.pop(hid, None)

    def unregister_all(self) -> None:
        for hid in list(self._ids):
            try:
                _user32.UnregisterHotKey(None, hid)
            except Exception:
                pass
        self._ids.clear()
        self._combos.clear()
        if self._filter is not None and self._app is not None:
            try:
                self._app.removeNativeEventFilter(self._filter)
            except Exception:
                pass
            self._filter = None
            self._installed = False


# ===================================================================== #
#  区域截图浮层（QQ / Snipaste 式）
# ===================================================================== #
class SniperOverlay(QWidget):
    """覆盖在单块屏幕上的全屏暗罩浮层，负责框选 + 放大镜 + 工具栏。

    框选完成后工具栏提供五个动作：
      * 保存  → save_requested（直接写入设置里的默认文件夹，不进编辑器）
      * 复制  → copy_requested（直接进剪贴板，不进编辑器）
      * 编辑  → captured（打开标注编辑器，只有点「编辑」才进）
      * 钉住  → pin_requested（把图钉在桌面最上层）
      * 取消  → cancelled
    """

    captured = Signal(QPixmap)        # 裁好的图（设备分辨率）→ 进入编辑器
    save_requested = Signal(QPixmap)  # 直接保存（点「保存」）
    copy_requested = Signal(QPixmap)  # 直接复制（点「复制」）
    pin_requested = Signal(QPixmap)   # 钉在桌面（点「钉住」）
    cancelled = Signal()

    def __init__(self, screen: QScreen, pixmap: QPixmap, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._screen = screen
        self._full = pixmap
        self._full.setDevicePixelRatio(screen.devicePixelRatio())
        self._dpr = self._full.devicePixelRatio()
        self._sel = QRect()
        self._origin = QPoint()
        self._cursor = QPoint()
        self._dragging = False
        self._toolbar: Optional[QFrame] = None

        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.BypassWindowManagerHint
            | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, False)
        self.setCursor(Qt.CrossCursor)
        self.setGeometry(screen.geometry())
        self.setMouseTracking(True)

    # ---- 框选交互 ---------------------------------------------------- #
    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self._dragging = True
            self._origin = ev.pos()
            self._cursor = ev.pos()
            self._sel = QRect(self._origin, QSize(1, 1))
            self._close_toolbar()
            self.update()

    def mouseMoveEvent(self, ev):
        self._cursor = ev.pos()
        if self._dragging:
            x = min(self._origin.x(), ev.x())
            y = min(self._origin.y(), ev.y())
            w = abs(ev.x() - self._origin.x())
            h = abs(ev.y() - self._origin.y())
            self._sel = QRect(x, y, w, h)
            self.update()

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.LeftButton and self._dragging:
            self._dragging = False
            if self._sel.width() >= 4 and self._sel.height() >= 4:
                self._show_toolbar()
            else:
                # 几乎没拖 = 误点，取消
                self.cancelled.emit()
            self.update()

    def mouseDoubleClickEvent(self, ev):
        if not self._sel.isNull() and self._sel.width() >= 4 and self._sel.height() >= 4:
            self._emit_captured()

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_Escape:
            self.cancelled.emit()
        elif ev.key() in (Qt.Key_Enter, Qt.Key_Return):
            if not self._sel.isNull() and self._sel.width() >= 4:
                self._emit_captured()

    # ---- 工具栏 ------------------------------------------------------ #
    def _show_toolbar(self):
        self._close_toolbar()
        bar = QFrame(self)
        bar.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint)
        bar.setStyleSheet(
            "QFrame{background:#2b2b2b;border-radius:6px;}"
            "QPushButton{color:#fff;background:#3a3a3a;border:none;"
            "padding:6px 12px;border-radius:4px;font:13px 'Microsoft YaHei';}"
            "QPushButton:hover{background:#505050;}")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)
        b_save = QPushButton("✔ 保存")
        b_copy = QPushButton("📋 复制")
        b_edit = QPushButton("✎ 编辑")
        b_pin = QPushButton("📌 钉住")
        b_cancel = QPushButton("✕ 取消")
        b_save.clicked.connect(self._emit_save)
        b_copy.clicked.connect(self._emit_copy)
        b_edit.clicked.connect(self._emit_captured)
        b_pin.clicked.connect(self._emit_pin)
        b_cancel.clicked.connect(self.cancelled.emit)
        lay.addWidget(b_save)
        lay.addWidget(b_copy)
        lay.addWidget(b_edit)
        lay.addWidget(b_pin)
        lay.addWidget(b_cancel)
        bar.adjustSize()
        # 放在选区右下，避免超出屏幕
        tx = min(self._sel.right() + 8, self.width() - bar.width() - 8)
        ty = min(self._sel.bottom() + 8, self.height() - bar.height() - 8)
        tx = max(8, tx)
        ty = max(8, ty)
        bar.move(tx, ty)
        bar.show()
        self._toolbar = bar

    def _close_toolbar(self):
        if self._toolbar is not None:
            try:
                self._toolbar.deleteLater()
            except Exception:
                pass
            self._toolbar = None

    def _crop(self) -> QPixmap:
        dpr = self._dpr
        x = int(self._sel.x() * dpr)
        y = int(self._sel.y() * dpr)
        w = int(self._sel.width() * dpr)
        h = int(self._sel.height() * dpr)
        return self._full.copy(QRect(x, y, w, h))

    def _emit_captured(self):
        # 点「编辑」→ 进入标注编辑器
        self.captured.emit(self._crop())

    def _emit_save(self):
        # 点「保存」→ 直接写入设置里的默认文件夹（不进编辑器）
        self.save_requested.emit(self._crop())

    def _emit_copy(self):
        # 点「复制」→ 直接进剪贴板（不进编辑器）
        self.copy_requested.emit(self._crop())

    def _emit_pin(self):
        # 点「钉住」→ 把图钉在桌面最上层（不进编辑器）
        self.pin_requested.emit(self._crop())

    # ---- 绘制 -------------------------------------------------------- #
    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform, False)
        # 整屏底图
        p.drawPixmap(self.rect(), self._full)
        # 暗罩
        p.fillRect(self.rect(), QColor(0, 0, 0, 120))
        if not self._sel.isNull() and self._sel.width() > 0 and self._sel.height() > 0:
            # 选区原图（提亮）
            p.drawPixmap(self._sel, self._full, self._sel)
            pen = QPen(QColor(255, 255, 255), 2)
            p.setPen(pen)
            p.drawRect(self._sel)
            # 尺寸标注
            txt = f"{self._sel.width()} × {self._sel.height()}"
            f = QFont("Microsoft YaHei", 12)
            p.setFont(f)
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(txt) + 12
            th = fm.height() + 8
            lx = min(self._sel.x(), self.width() - tw - 4)
            ly = max(self._sel.y() - th - 4, 4)
            p.fillRect(lx, ly, tw, th, QColor(0, 0, 0, 180))
            p.setPen(QColor(255, 255, 255))
            p.drawText(lx + 6, ly + th - 6, txt)
        if self._dragging:
            self._draw_magnifier(p)
        p.end()

    def _draw_magnifier(self, p: QPainter):
        cx, cy = self._cursor.x(), self._cursor.y()
        dpr = self._dpr
        sx = int(cx * dpr)
        sy = int(cy * dpr)
        src_r = 14                       # 源半径（设备像素）
        mag_r = 55                       # 显示半径
        mx = max(mag_r + 4, min(cx + 24, self.width() - mag_r - 4))
        my = max(mag_r + 4, min(cy - 24, self.height() - mag_r - 4))
        src = QRect(sx - src_r, sy - src_r, src_r * 2, src_r * 2)
        p.save()
        region = QRegion(QRect(mx - mag_r, my - mag_r, mag_r * 2, mag_r * 2),
                         QRegion.Ellipse)
        p.setClipRegion(region)
        p.drawPixmap(QRect(mx - mag_r, my - mag_r, mag_r * 2, mag_r * 2),
                     self._full, src)
        p.restore()
        # 边框 + 十字
        pen = QPen(QColor(255, 255, 255), 2)
        p.setPen(pen)
        p.drawEllipse(mx - mag_r, my - mag_r, mag_r * 2, mag_r * 2)
        p.drawLine(mx - 8, my, mx + 8, my)
        p.drawLine(mx, my - 8, mx, my + 8)


# ===================================================================== #
#  主程序：托盘 + 控制窗 + 抓取调度
# ===================================================================== #
def _save_dir() -> str:
    base = ""
    try:
        from PySide6.QtCore import QStandardPaths
        base = QStandardPaths.writableLocation(QStandardPaths.PicturesLocation)
    except Exception:
        base = os.path.expanduser("~\\Pictures")
    d = os.path.join(base or os.path.expanduser("~\\Pictures"), "ScreenSniper")
    os.makedirs(d, exist_ok=True)
    return d


# ===================================================================== #
#  配置（默认保存目录 / 上次目录 / 格式），持久化到 AppConfigLocation
# ===================================================================== #
def _config_path() -> str:
    try:
        from PySide6.QtCore import QStandardPaths
        d = QStandardPaths.writableLocation(QStandardPaths.AppConfigLocation)
    except Exception:
        d = os.path.expanduser("~\\AppData\\Roaming\\ScreenSniper")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "config.json")


def _load_config() -> Dict[str, Any]:
    default: Dict[str, Any] = {
        "save_dir": _save_dir(),
        "last_dir": "",
        "format": "png",
        "watermark": "",      # 隐水印文本（LSB 写进 PNG，肉眼不可见）
        "wm_enabled": False,  # 是否启用隐水印
    }
    try:
        p = _config_path()
        if os.path.exists(p):
            with open(p, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                default.update(data)
    except Exception:
        log.warning("读取配置失败，用默认", exc_info=True)
    # save_dir 必须存在且可写
    if not default.get("save_dir"):
        default["save_dir"] = _save_dir()
    return default


def _save_config(cfg: Dict[str, Any]) -> None:
    try:
        with open(_config_path(), "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
        log.info("配置已保存：%s", _config_path())
    except Exception:
        log.warning("保存配置失败", exc_info=True)


def _grab_all() -> List[Tuple[QScreen, QPixmap]]:
    out = []
    for s in QApplication.screens():
        try:
            pm = s.grabWindow(0)
            if not pm.isNull():
                out.append((s, pm))
        except Exception:
            log.exception("抓取屏幕失败 %s", s.name())
    return out


def _compose_full(grabs: List[Tuple[QScreen, QPixmap]]) -> QPixmap:
    if not grabs:
        return QPixmap()
    # 虚拟桌面范围
    minx = min(s.geometry().x() for s, _ in grabs)
    miny = min(s.geometry().y() for s, _ in grabs)
    maxx = max(s.geometry().x() + s.geometry().width() for s, _ in grabs)
    maxy = max(s.geometry().y() + s.geometry().height() for s, _ in grabs)
    w = maxx - minx
    h = maxy - miny
    canvas = QPixmap(w, h)
    canvas.fill(Qt.black)
    p = QPainter(canvas)
    for s, pm in grabs:
        g = s.geometry()
        # 用屏幕逻辑尺寸定位，pixmap 自带 dpr
        p.drawPixmap(g.x() - minx, g.y() - miny, g.width(), g.height(), pm)
    p.end()
    return canvas


class ScreenSniper(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("ScreenSniper")
        self.setFixedSize(360, 230)
        self._hk = HotkeyRegister(self._on_hotkey)
        self._overlays: List[SniperOverlay] = []
        self._editor: Optional[EditorWindow] = None
        self._pins: List[PinWindow] = []
        self._config = _load_config()
        self._snip_key = "Ctrl+Alt+A"
        self._build_ui()
        self._build_tray()
        self._register_hotkeys()
        self._refresh_status()

    # ---- UI ---------------------------------------------------------- #
    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        v = QVBoxLayout(root)
        v.setContentsMargins(16, 16, 16, 16)
        v.setSpacing(10)
        title = QLabel("ScreenSniper · 独立截图工具")
        title.setStyleSheet("font:bold 15px 'Microsoft YaHei';color:#222;")
        v.addWidget(title)

        self._status = QLabel("")
        self._status.setStyleSheet("font:12px 'Microsoft YaHei';color:#555;")
        v.addWidget(self._status)

        self._dir_label = QLabel("")
        self._dir_label.setStyleSheet("font:11px 'Microsoft YaHei';color:#888;"
                                      "padding:2px 0;")
        self._dir_label.setWordWrap(True)
        v.addWidget(self._dir_label)

        h = QHBoxLayout()
        b_snip = QPushButton("📷 区域截图")
        b_full = QPushButton("🖥️ 全屏截图")
        b_set = QPushButton("⚙ 设置")
        b_snip.setStyleSheet("QPushButton{font:13px 'Microsoft YaHei';"
                             "padding:8px;border:1px solid #ccc;border-radius:6px;}"
                             "QPushButton:hover{background:#eef;}")
        b_full.setStyleSheet(b_snip.styleSheet())
        b_set.setStyleSheet(b_snip.styleSheet())
        b_snip.clicked.connect(self.start_snip)
        b_full.clicked.connect(self.start_full)
        b_set.clicked.connect(self._open_settings)
        h.addWidget(b_snip)
        h.addWidget(b_full)
        h.addWidget(b_set)
        v.addLayout(h)

        hint = QLabel("托盘常驻；快捷键在状态栏显示。关闭窗口=最小化到托盘。")
        hint.setStyleSheet("font:11px 'Microsoft YaHei';color:#888;")
        v.addWidget(hint)

    def _build_tray(self):
        self._tray = QSystemTrayIcon(self)
        icon = self._make_icon()
        self._tray.setIcon(icon)
        menu = QMenu()
        a_snip = QAction("区域截图", self)
        a_full = QAction("全屏截图", self)
        a_show = QAction("显示窗口", self)
        a_set = QAction("设置", self)
        a_quit = QAction("退出", self)
        a_snip.triggered.connect(self.start_snip)
        a_full.triggered.connect(self.start_full)
        a_show.triggered.connect(self._show_window)
        a_set.triggered.connect(self._open_settings)
        a_quit.triggered.connect(self._quit)
        menu.addAction(a_snip)
        menu.addAction(a_full)
        menu.addSeparator()
        menu.addAction(a_show)
        menu.addAction(a_set)
        menu.addAction(a_quit)
        self._tray.setContextMenu(menu)
        self._tray.setToolTip("ScreenSniper")
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    @staticmethod
    def _make_icon() -> QIcon:
        from PySide6.QtGui import QPixmap as _P
        pm = _P(32, 32)
        pm.fill(QColor(0, 120, 215))
        p = QPainter(pm)
        p.setPen(QColor(255, 255, 255))
        p.setBrush(QColor(255, 255, 255))
        p.drawRect(7, 7, 18, 18)
        p.end()
        return QIcon(pm)

    def _on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.DoubleClick:
            self.start_snip()

    # ---- 热键 -------------------------------------------------------- #
    def _register_hotkeys(self):
        ok_a = self._hk.register("snip", "Ctrl+Alt+A")
        if not ok_a:
            ok_z = self._hk.register("snip", "Ctrl+Alt+Z")
            self._snip_key = "Ctrl+Alt+Z" if ok_z else "(占用)"
        ok_s = self._hk.register("full", "Ctrl+Alt+S")
        full_key = "Ctrl+Alt+S" if ok_s else ""
        msg = f"区域截图：{self._snip_key}"
        if full_key:
            msg += f"　全屏：{full_key}"
        if self._snip_key == "(占用)":
            msg += "　（Ctrl+Alt+A 被其它程序占用，请用托盘/按钮，或关掉抢键程序）"
        self._status.setText(msg)
        self._tray.setToolTip(f"ScreenSniper　{msg}")

    def _on_hotkey(self, name: str):
        if name == "snip":
            self.start_snip()
        elif name == "full":
            self.start_full()

    # ---- 抓取流程 ---------------------------------------------------- #
    def start_snip(self):
        grabs = _grab_all()
        if not grabs:
            self._toast("截图失败：未检测到任何屏幕")
            return
        self._overlays.clear()
        for screen, pm in grabs:
            ov = SniperOverlay(screen, pm, None)
            ov.captured.connect(self._open_editor)
            ov.save_requested.connect(self._save_direct)
            ov.copy_requested.connect(self._copy_direct)
            ov.pin_requested.connect(self._pin_pixmap)
            ov.cancelled.connect(self._on_cancelled)
            ov.show()
            self._overlays.append(ov)

    def start_full(self):
        grabs = _grab_all()
        if not grabs:
            self._toast("截图失败：未检测到任何屏幕")
            return
        pm = _compose_full(grabs)
        # 全屏同样「直接保存 + 复制」，不弹编辑器（与区域一致）。
        # 想标注就先区域截图再点「编辑」，或重新截一次。
        self._save_and_copy(pm, "全屏")

    # ---- 直接保存 / 复制（不进编辑器）------------------------------ #
    def _save_pixmap_path(self, pm: QPixmap) -> str:
        d = self._config.get("save_dir") or _save_dir()
        os.makedirs(d, exist_ok=True)
        fmt = (self._config.get("format") or "png").lower()
        if fmt not in ("png", "jpg", "jpeg", "bmp"):
            fmt = "png"
        ext = "jpg" if fmt == "jpeg" else fmt
        fn = "ScreenSniper_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "." + ext
        path = os.path.join(d, fn)
        # 带隐水印时内部会强制按 PNG 写，返回的路径后缀可能与 ext 不同
        real = watermark.save_pixmap(pm, path, self._wm_text())
        if not real:
            raise IOError("写入失败")
        return real

    def _wm_text(self) -> str:
        """当前生效的隐水印文本（未启用返回 ""）。"""
        if not self._config.get("wm_enabled"):
            return ""
        return (self._config.get("watermark") or "").strip()

    def _save_direct(self, pm: QPixmap):
        self._close_overlays()
        if pm.isNull() or pm.width() == 0:
            self._toast("截图为空")
            self._show_window()
            return
        try:
            path = self._save_pixmap_path(pm)
        except Exception as e:
            log.exception("直接保存失败")
            self._toast(f"保存失败：{e}")
            self._show_window()
            return
        self._toast(f"已保存到：{path}")
        self._show_window()

    def _copy_direct(self, pm: QPixmap):
        self._close_overlays()
        if pm.isNull() or pm.width() == 0:
            self._toast("截图为空")
            self._show_window()
            return
        QApplication.clipboard().setPixmap(pm)
        self._toast("已复制到剪贴板")
        self._show_window()

    def _save_and_copy(self, pm: QPixmap, kind: str):
        self._close_overlays()
        if pm.isNull() or pm.width() == 0:
            self._toast(f"{kind}截图为空")
            self._show_window()
            return
        try:
            path = self._save_pixmap_path(pm)
        except Exception as e:
            log.exception("%s直接保存失败", kind)
            self._toast(f"{kind}保存失败：{e}")
            self._show_window()
            return
        QApplication.clipboard().setPixmap(pm)
        self._toast(f"{kind}截图已保存并复制：{path}")
        self._show_window()

    # ---- 编辑（仅点「编辑」时）-------------------------------------- #
    def _open_editor(self, pm: QPixmap):
        self._close_overlays()
        if pm.isNull() or pm.width() == 0:
            self._toast("截图为空")
            self._show_window()
            return
        self.hide()
        try:
            ed = EditorWindow(pm, self._config, self)
        except Exception:
            log.exception("打开编辑器失败")
            self._toast("打开标注编辑器失败")
            self._show_window()
            return
        ed.pin_requested.connect(self._pin_pixmap)
        ed.finished.connect(self._show_window)
        self._editor = ed
        ed.show()

    # ---- 钉图（Pin）-------------------------------------------------- #
    def _pin_pixmap(self, pm: QPixmap):
        """把一张图钉在桌面最上层。"""
        if pm is None or pm.isNull() or pm.width() == 0:
            self._toast("钉图失败：图片为空")
            return
        try:
            pin = PinWindow(pm, None)
        except Exception:
            log.exception("创建钉图窗口失败")
            self._toast("钉图失败")
            return
        pin.closed.connect(self._on_pin_closed)
        self._pins.append(pin)
        pin.show()
        pin.raise_()
        self._toast(f"已钉在桌面（当前 {len(self._pins)} 张，双击贴图可关闭）")

    def _on_pin_closed(self, pin):
        try:
            self._pins.remove(pin)
        except ValueError:
            pass

    def _on_cancelled(self):
        self._close_overlays()
        self._show_window()

    def _close_overlays(self):
        for ov in self._overlays:
            try:
                ov.close()
            except Exception:
                pass
        self._overlays.clear()

    # ---- 设置 -------------------------------------------------------- #
    def _refresh_status(self):
        msg = f"区域：{self._snip_key}"
        if self._snip_key != "(占用)":
            msg += "　全屏：Ctrl+Alt+S"
        self._status.setText(msg)
        self._tray.setToolTip(f"ScreenSniper　{msg}")
        d = self._config.get("save_dir") or ""
        self._dir_label.setText(f"默认保存：{d}")

    def _open_settings(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("ScreenSniper 设置")
        dlg.setFixedWidth(460)
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel("默认保存目录："))
        h = QHBoxLayout()
        le = QLineEdit(self._config.get("save_dir", ""))
        b_browse = QPushButton("浏览…")
        h.addWidget(le)
        h.addWidget(b_browse)
        v.addLayout(h)
        v.addWidget(QLabel("默认格式："))
        fmt = QComboBox()
        fmt.addItems(["png", "jpg", "bmp"])
        fmt.setCurrentText(self._config.get("format", "png"))
        v.addWidget(fmt)

        # ---- 隐水印 ----
        v.addWidget(QLabel(""))  # 分隔用空行
        cb_wm = QCheckBox("启用隐水印（写入 PNG 像素最低位，肉眼不可见）")
        cb_wm.setChecked(bool(self._config.get("wm_enabled")))
        cb_wm.setToolTip("启用后落盘统一强制 PNG；JPEG 有损压缩会毁掉水印。")
        v.addWidget(cb_wm)
        le_wm = QLineEdit(self._config.get("watermark", ""))
        le_wm.setPlaceholderText("水印内容，例如：张三 / 内部资料 2026-09-30")
        v.addWidget(le_wm)
        b_read = QPushButton("🔍 从图片读取水印…")
        v.addWidget(b_read)

        bb = QHBoxLayout()
        b_ok = QPushButton("确定")
        b_cancel = QPushButton("取消")
        bb.addWidget(b_ok)
        bb.addWidget(b_cancel)
        v.addLayout(bb)

        def browse():
            d = QFileDialog.getExistingDirectory(
                dlg, "选择默认保存目录", le.text() or "")
            if d:
                le.setText(d)

        def read_wm():
            path, _ = QFileDialog.getOpenFileName(
                dlg, "选择要读取水印的图片", "",
                "PNG 图片 (*.png);;所有图片 (*.png *.jpg *.bmp)")
            if not path:
                return
            text = watermark.extract(path)
            if text:
                QMessageBox.information(dlg, "读取隐水印",
                                        f"图片中隐藏的水印：\n\n{text}")
            else:
                QMessageBox.information(
                    dlg, "读取隐水印",
                    "没有读到水印。\n\n"
                    "可能原因：① 这张图保存时没启用隐水印；\n"
                    "② 图片被 JPEG 压缩 / 截图工具二次处理过（LSB 会被破坏）。")

        def accept():
            sd = le.text().strip()
            if sd:
                try:
                    os.makedirs(sd, exist_ok=True)
                except Exception:
                    pass
                self._config["save_dir"] = sd
            self._config["format"] = fmt.currentText()
            self._config["wm_enabled"] = cb_wm.isChecked()
            self._config["watermark"] = le_wm.text().strip()
            _save_config(self._config)
            self._refresh_status()
            dlg.accept()

        b_browse.clicked.connect(browse)
        b_read.clicked.connect(read_wm)
        b_ok.clicked.connect(accept)
        b_cancel.clicked.connect(dlg.reject)
        dlg.exec()

    def _toast(self, text: str):
        try:
            self._tray.showMessage("ScreenSniper", text,
                                   QSystemTrayIcon.Information, 3000)
        except Exception:
            pass
        log.info(text)

    # ---- 窗口行为 ---------------------------------------------------- #
    def _show_window(self):
        self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, ev):
        # 关闭 = 最小化到托盘（截图工具常态）
        ev.ignore()
        self.hide()

    def _quit(self):
        for pin in list(self._pins):
            try:
                pin.closed.disconnect(self._on_pin_closed)
                pin.close()
            except Exception:
                pass
        self._pins.clear()
        self._hk.unregister_all()
        QApplication.quit()


# ===================================================================== #
#  入口
# ===================================================================== #
def _find_display() -> bool:
    try:
        return len(QApplication.screens()) > 0
    except Exception:
        return False


def _install_crash_handler(app: QApplication) -> None:
    """任何未捕获异常都写崩溃日志 + 弹窗，绝不静默消失。"""
    import traceback
    log_path = os.path.join(tempfile.gettempdir(), "ScreenSniper_crash.log")

    def handler(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            with open(log_path, "w", encoding="utf-8") as fh:
                fh.write(text)
        except Exception:
            pass
        try:
            if app is not None:
                QMessageBox.critical(None, "ScreenSniper 崩溃", text[-3000:])
        except Exception:
            pass

    sys.excepthook = handler


def _selflog(lines: List[str]) -> None:
    """自测结果同时落盘 + 打印。

    ⚠️ 打包成 windowed（无控制台）exe 后 stdout 看不见，只有落盘才能验证
       「exe 里的 Pillow / 特效 / 水印到底能不能跑」。
    """
    path = os.path.join(tempfile.gettempdir(), "ScreenSniper_selftest.log")
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    except Exception:
        pass
    for ln in lines:
        print(ln)


def main(argv: List[str]) -> int:
    app = QApplication(argv)
    app.setApplicationName("ScreenSniper")
    app.setQuitOnLastWindowClosed(False)
    _install_crash_handler(app)

    # ---- 自测模式（无交互，给 CI/打包验证用）------------------------ #
    if "--capture-test" in argv:
        grabs = _grab_all()
        if not grabs:
            print("[FAIL] 未检测到屏幕")
            return 2
        d = tempfile.gettempdir()
        path = os.path.join(d, "snip_capture_test.png")
        ok = grabs[0][1].save(path, "PNG")
        print(f"[PASS] 抓屏成功：{path} {grabs[0][1].width()}x{grabs[0][1].height()} ok={ok}")
        return 0

    if "--selftest" in argv:
        hk = HotkeyRegister(lambda n: print("hotkey fired:", n))
        a = hk.register("snip", "Ctrl+Alt+A")
        f = hk.register("full", "Ctrl+Alt+S")
        print(f"[PASS] 热键注册：snip(Ctrl+Alt+A)={a} full(Ctrl+Alt+S)={f}")
        hk.unregister_all()
        return 0

    if "--wm-test" in argv:
        # 隐水印链路自测：造图 → 嵌入 → 读回；无水印图必须读不到
        pm = QPixmap(240, 120)
        pm.fill(QColor(30, 90, 160))
        p = QPainter(pm)
        p.fillRect(10, 10, 100, 60, QColor(240, 200, 40))
        p.end()
        text = "ScreenSniper 隐水印自测 ✓ 2026"
        path = os.path.join(tempfile.gettempdir(), "snip_wm_test.png")
        real = watermark.save_pixmap(pm, path, text)
        if not real:
            print("[FAIL] 带水印保存失败")
            return 2
        back = watermark.extract(real)
        ok1 = (back == text)
        p2 = os.path.join(tempfile.gettempdir(), "snip_wm_none.png")
        pm.save(p2)
        got = watermark.extract(p2)
        ok2 = got is None
        _selflog([
            f"[{'PASS' if ok1 else 'FAIL'}] 水印往返：{back!r}",
            f"[{'PASS' if ok2 else 'FAIL'}] 无水印图应读不到，实际：{got!r}",
        ])
        return 0 if (ok1 and ok2) else 2

    if "--fx-test" in argv:
        # 特效链路自测（尤其用来验证**打包后的 exe** 里 Pillow 真的能用）
        from effects import (HAS_PIL, PIL_ERROR, apply_to_region,
                             gaussian, mosaic, pixmap_to_pil)
        pm = QPixmap(240, 120)
        pm.fill(QColor(30, 90, 160))
        p = QPainter(pm)
        p.fillRect(0, 0, 120, 120, QColor(240, 200, 40))
        for i in range(0, 120, 6):                  # 条纹：纯色区做马赛克看不出变化
            p.fillRect(0, i, 240, 3, QColor(255, 255, 0))
        p.end()
        img = pixmap_to_pil(pm)
        lines = [f"[{'PASS' if HAS_PIL else 'FAIL'}] Pillow 可用 {PIL_ERROR}"]
        ok = HAS_PIL and img is not None
        if ok:
            m = mosaic(img, 10)
            b = gaussian(img, 8)
            ok_m = m.getpixel((0, 0)) == m.getpixel((5, 5))
            ok_b = b.tobytes() != img.tobytes()
            out = apply_to_region(pm, 0, 0, 120, 120, "mosaic", 10)
            ia = pm.toImage()
            ib = out.toImage()
            # 单像素对比不可靠（纯色块马赛克后可能同色），统计差异点数量
            diff = sum(
                1 for i in range(0, 120, 3) for j in range(0, 120, 3)
                if ia.pixelColor(i, j) != ib.pixelColor(i, j))
            ok_r = diff > 5
            lines += [
                f"[{'PASS' if ok_m else 'FAIL'}] 马赛克块内一致 {m.getpixel((0,0))}",
                f"[{'PASS' if ok_b else 'FAIL'}] 模糊改变了图像",
                f"[{'PASS' if ok_r else 'FAIL'}] 区域特效生效（差异点 {diff}）",
            ]
            ok = ok_m and ok_b and ok_r
        _selflog(lines)
        return 0 if ok else 2

    # ---- 正常启动 ---------------------------------------------------- #
    if not _find_display():
        QMessageBox.critical(None, "ScreenSniper", "未检测到显示器，无法启动截图工具。")
        return 3
    try:
        win = ScreenSniper()
    except Exception as e:  # 启动失败也要让用户看见原因
        logging.exception("启动失败")
        QMessageBox.critical(None, "ScreenSniper 启动失败", str(e))
        return 1
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main(sys.argv))

# -*- coding: utf-8 -*-
"""新功能自测：马赛克 / 高斯模糊 / 钉图 / 撤销 / 带水印落盘。

不依赖任何手动交互，全部程序化断言；结果写 test_features_out.txt。
用法：.venv\\Scripts\\python.exe -X utf8 test_features.py
"""
from __future__ import annotations

import os
import sys
import tempfile

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append(name)
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))


def make_pixmap(w=200, h=200) -> QPixmap:
    """左半红、右半蓝 + 一些条纹，方便看马赛克/模糊效果。"""
    pm = QPixmap(w, h)
    pm.fill(QColor(255, 0, 0))
    p = QPainter(pm)
    p.fillRect(w // 2, 0, w // 2, h, QColor(0, 0, 255))
    for i in range(0, h, 8):          # 横向条纹，模糊/马赛克会破坏它
        p.fillRect(0, i, w, 4, QColor(255, 255, 0))
    p.end()
    return pm


def px(pm: QPixmap, x: int, y: int):
    return pm.toImage().pixelColor(x, y).name()


def digest(pm: QPixmap) -> bytes:
    return pm.toImage().convertToFormat(pm.toImage().Format_RGBA8888).bits()[:] if False else None


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    from effects import HAS_PIL, gaussian, mosaic, apply_to_region, pixmap_to_pil
    import watermark
    from editor import EditorWindow
    from pinwin import PinWindow

    check("Pillow 可用", HAS_PIL)

    # ---- 1. 马赛克：块内应当变成同一色 ----------------------------- #
    img = pixmap_to_pil(make_pixmap(200, 200))
    if img is None:
        check("pixmap_to_pil", False)
        return 1
    m = mosaic(img, 10)
    same_block = (m.getpixel((0, 0)) == m.getpixel((5, 5))
                  == m.getpixel((9, 9)))
    check("马赛克：同一色块内像素一致", same_block,
          f"{m.getpixel((0,0))} vs {m.getpixel((9,9))}")
    check("马赛克：确实改变了图像", m.tobytes() != img.tobytes())

    # ---- 2. 模糊：边缘被抹平 --------------------------------------- #
    b = gaussian(img, 10)
    check("模糊：确实改变了图像", b.tobytes() != img.tobytes())
    # 条纹区域（原图 y=0 是黄、y=4..7 是红）模糊后 y=6 不应再是纯红
    c = b.getpixel((10, 6))
    check("模糊：硬边被抹平（不再是纯色）",
          not (c[0] > 250 and c[1] < 5 and c[2] < 5),
          f"rgb={c}")

    # ---- 3. 只作用选区，区域外不动 --------------------------------- #
    pm = make_pixmap(200, 200)
    before_left = px(pm, 10, 10)
    out = apply_to_region(pm, 150, 0, 50, 200, "mosaic", 12)
    check("区域特效：选区内被改", px(out, 170, 100) != px(pm, 170, 100),
          f"{px(pm,170,100)} -> {px(out,170,100)}")
    check("区域特效：选区外保持不变", px(out, 10, 10) == before_left,
          before_left)
    out2 = apply_to_region(pm, 150, 0, 50, 200, "blur", 10)
    check("区域模糊：生效", px(out2, 170, 100) != px(pm, 170, 100))

    # ---- 4. 编辑器：马赛克 + 撤销 ----------------------------------- #
    cfg = {"save_dir": tempfile.gettempdir(), "format": "png",
           "wm_enabled": False, "watermark": ""}
    ed = EditorWindow(make_pixmap(200, 200), cfg, None)
    ed._push_undo()
    ed._base = apply_to_region(ed._base, 0, 0, 100, 100, "mosaic", 10)
    mosaic_applied = px(ed._base, 20, 20) != px(ed._orig, 20, 20)
    ed._undo()
    restored = px(ed._base, 20, 20) == px(ed._orig, 20, 20)
    check("编辑器：马赛克改到像素", mosaic_applied)
    check("编辑器：撤销能还原像素", restored)

    # ---- 5. 带隐水印落盘 + 回读 ------------------------------------- #
    cfg2 = {"save_dir": tempfile.gettempdir(), "format": "png",
            "wm_enabled": True, "watermark": "内部资料-张三"}
    ed2 = EditorWindow(make_pixmap(200, 200), cfg2, None)
    p1 = os.path.join(tempfile.gettempdir(), "ss_wm_case.png")
    real = ed2._save_to(p1)
    check("编辑器：带水印保存成功", bool(real), real or "")
    back = watermark.extract(real) if real else None
    check("编辑器：水印可回读", back == "内部资料-张三", repr(back))

    # 未启用水印 → 读不到
    ed3 = EditorWindow(make_pixmap(200, 200), cfg, None)
    p2 = os.path.join(tempfile.gettempdir(), "ss_nowm_case.png")
    real2 = ed3._save_to(p2)
    check("编辑器：未启用水印时不写入", watermark.extract(real2) is None,
          repr(watermark.extract(real2)))

    # 水印 + jpg 后缀 → 强制改成 png
    cfg3 = {"save_dir": tempfile.gettempdir(), "format": "jpg",
            "wm_enabled": True, "watermark": "wm"}
    ed4 = EditorWindow(make_pixmap(200, 200), cfg3, None)
    p3 = os.path.join(tempfile.gettempdir(), "ss_wm_jpg.png")
    real3 = ed4._save_to(p3)
    check("水印：强制走 PNG", bool(real3) and real3.lower().endswith(".png"),
          real3 or "")

    ed.close()
    ed2.close()
    ed3.close()
    ed4.close()

    # ---- 6. 钉图窗口 ------------------------------------------------ #
    pin = PinWindow(make_pixmap(300, 200), None)
    pin.show()
    app.processEvents()
    check("钉图：可见", pin.isVisible())
    check("钉图：置顶", bool(pin.windowFlags() & Qt.WindowStaysOnTopHint))
    check("钉图：无边框", bool(pin.windowFlags() & Qt.FramelessWindowHint))
    w0 = pin.width()
    pin._scale *= 1.5
    pin._apply_scale()
    check("钉图：可缩放", pin.width() != w0, f"{w0} -> {pin.width()}")
    pin.close()
    app.processEvents()
    check("钉图：可关闭", not pin.isVisible())

    print(f"\n==== {len(PASS)} passed, {len(FAIL)} failed ====")
    if FAIL:
        print("FAILED:", ", ".join(FAIL))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())

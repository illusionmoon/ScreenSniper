# -*- coding: utf-8 -*-
"""图像特效：马赛克（像素化）/ 高斯模糊，以及 QPixmap <-> PIL.Image 互转。

依赖 Pillow（打包时一起带上）。转换走 PNG 字节往返——不踩 stride / 通道顺序
的坑，比手工搬像素稳。

对外接口：
  * pixmap_to_pil(pm) -> Image | None
  * pil_to_pixmap(img) -> QPixmap
  * mosaic(img, block) -> Image       马赛克
  * gaussian(img, radius) -> Image    高斯模糊
  * apply_to_region(pm, rect, kind, strength) -> QPixmap   只处理一块区域
"""
from __future__ import annotations

import io
from typing import Optional

from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QPixmap

try:
    from PIL import Image, ImageFilter
    HAS_PIL = True
    PIL_ERROR = ""
except Exception as _e:  # 打包缺失 / 环境问题都要能说清楚
    Image = None  # type: ignore
    ImageFilter = None  # type: ignore
    HAS_PIL = False
    PIL_ERROR = str(_e)


def _nearest():
    """兼容不同 Pillow 版本的重采样常量。"""
    resampling = getattr(Image, "Resampling", None)
    return resampling.NEAREST if resampling is not None else Image.NEAREST


# --------------------------------------------------------------------- #
#  QPixmap <-> PIL.Image
# --------------------------------------------------------------------- #
def pixmap_to_pil(pm: QPixmap):
    """QPixmap -> PIL.Image（RGBA）。失败返回 None。"""
    if pm is None or pm.isNull() or not HAS_PIL:
        return None
    ba = QByteArray()
    buf = QBuffer(ba)
    if not buf.open(QIODevice.WriteOnly):
        return None
    ok = pm.save(buf, "PNG")
    buf.close()
    if not ok:
        return None
    try:
        return Image.open(io.BytesIO(bytes(ba.data()))).convert("RGBA")
    except Exception:
        return None


def pil_to_pixmap(img) -> QPixmap:
    """PIL.Image -> QPixmap。失败返回空 QPixmap。"""
    pm = QPixmap()
    if img is None or not HAS_PIL:
        return pm
    try:
        bio = io.BytesIO()
        img.save(bio, "PNG")
        pm.loadFromData(bio.getvalue(), "PNG")
    except Exception:
        pass
    return pm


# --------------------------------------------------------------------- #
#  特效
# --------------------------------------------------------------------- #
def mosaic(img, block: int = 12):
    """马赛克：缩到 1/block 再最近邻放大回原尺寸 → 色块化。"""
    if img is None or not HAS_PIL:
        return img
    block = max(2, int(block))
    w, h = img.size
    if w <= 0 or h <= 0:
        return img
    bw = max(1, w // block)
    bh = max(1, h // block)
    small = img.resize((bw, bh), _nearest())
    return small.resize((w, h), _nearest())


def gaussian(img, radius: float = 8.0):
    """高斯模糊。radius 越大越糊。"""
    if img is None or not HAS_PIL:
        return img
    radius = max(0.5, float(radius))
    return img.filter(ImageFilter.GaussianBlur(radius))


def apply_to_region(pm: QPixmap, x: int, y: int, w: int, h: int,
                    kind: str, strength: int) -> QPixmap:
    """把马赛克/模糊**烤进**原图的指定区域，返回新的 QPixmap。

    原图不变（返回副本）。区域非法 / 特效不可用 → 原样返回原图副本。
    """
    out = QPixmap(pm)
    if pm.isNull() or w < 2 or h < 2:
        return out
    # 裁剪到图像范围内
    x = max(0, min(x, pm.width() - 1))
    y = max(0, min(y, pm.height() - 1))
    w = max(1, min(w, pm.width() - x))
    h = max(1, min(h, pm.height() - y))
    if not HAS_PIL:
        return out

    sub = pm.copy(x, y, w, h)
    img = pixmap_to_pil(sub)
    if img is None:
        return out
    if kind == "mosaic":
        img = mosaic(img, max(2, int(strength)))
    elif kind == "blur":
        img = gaussian(img, max(1, int(strength)))
    new_sub = pil_to_pixmap(img)
    if new_sub.isNull():
        return out
    from PySide6.QtGui import QPainter
    p = QPainter(out)
    p.drawPixmap(x, y, new_sub)
    p.end()
    return out

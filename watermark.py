# -*- coding: utf-8 -*-
"""隐水印：LSB 隐写——把一段文本藏进 PNG 像素的最低位，**肉眼完全看不见**。

数据布局（写入 R/G/B 通道的最低位，跳过 Alpha）：
    magic(8B, b"SSNIPER1") + 长度(4B 大端) + UTF-8 文本

只对 **PNG（无损）** 可靠；JPEG 是有损压缩，会把它毁掉，所以带水印落盘时
统一强制存 PNG（见 save_pixmap）。

对外接口：
  * capacity_bytes(pm) -> int              能藏多少字节
  * save_pixmap(pm, path, text) -> bool    渲染 + 可选嵌水印 + 落盘
  * extract(path) -> str | None            从图片里读回水印
"""
from __future__ import annotations

import os
from typing import Optional

from PySide6.QtGui import QPixmap

MAGIC = b"SSNIPER1"
HEADER = len(MAGIC) + 4          # 8 + 4
MAX_TEXT = 20000                 # 上限，防止读到脏数据时申请巨量内存

try:
    from PIL import Image
    HAS_PIL = True
except Exception:
    Image = None  # type: ignore
    HAS_PIL = False

from effects import pixmap_to_pil


# --------------------------------------------------------------------- #
#  位 <-> 字节
# --------------------------------------------------------------------- #
def _bytes_to_bits(data: bytes) -> list:
    out = []
    for b in data:
        for i in range(7, -1, -1):      # MSB first
            out.append((b >> i) & 1)
    return out


def _bits_to_bytes(bits: list) -> bytes:
    out = bytearray()
    for i in range(0, len(bits) - 7, 8):
        v = 0
        for j in range(8):
            v = (v << 1) | (bits[i + j] & 1)
        out.append(v)
    return bytes(out)


def _channel_positions(n_bytes_total: int):
    """生成可用通道在 RGBA 字节流里的下标（跳过 alpha）。"""
    pos = 0
    i = 0
    while pos < n_bytes_total:
        if (i % 4) != 3:                # 0=R 1=G 2=B 3=A
            yield i
            pos += 1
        i += 1


# --------------------------------------------------------------------- #
#  嵌入 / 提取
# --------------------------------------------------------------------- #
def embed(img, text: str):
    """把文本嵌进 PIL.Image（RGBA）的最低位，返回新 Image。容量不足抛 ValueError。"""
    if not HAS_PIL:
        raise RuntimeError("缺少 Pillow，无法写入隐水印")
    img = img.convert("RGBA")
    data = text.encode("utf-8")
    payload = MAGIC + len(data).to_bytes(4, "big") + data
    bits = _bytes_to_bits(payload)
    raw = bytearray(img.tobytes())
    need = len(bits)
    if need > len(raw) - len(raw) // 4:
        raise ValueError("图片太小，藏不下这段水印")
    idx = 0
    for i in _channel_positions(need):
        raw[i] = (raw[i] & 0xFE) | bits[idx]
        idx += 1
        if idx >= need:
            break
    return Image.frombytes("RGBA", img.size, bytes(raw))


def extract_from_image(img) -> Optional[str]:
    """从 PIL.Image 里读回水印文本；没有则返回 None。"""
    if not HAS_PIL:
        return None
    try:
        img = img.convert("RGBA")
        raw = img.tobytes()
        # 1) magic
        head_bits = []
        for i in _channel_positions(HEADER * 8):
            head_bits.append(raw[i] & 1)
        if _bits_to_bytes(head_bits)[:len(MAGIC)] != MAGIC:
            return None
        # 2) 长度
        n = int.from_bytes(_bits_to_bytes(head_bits[len(MAGIC) * 8:]), "big")
        if n <= 0 or n > MAX_TEXT:
            return None
        # 3) 正文
        total_bits = (HEADER + n) * 8
        bits = []
        for i in _channel_positions(total_bits):
            bits.append(raw[i] & 1)
        body = bits[HEADER * 8:]
        return _bits_to_bytes(body).decode("utf-8", errors="replace")
    except Exception:
        return None


def extract(path: str) -> Optional[str]:
    """从图片文件读回水印文本；没有/失败返回 None。"""
    if not HAS_PIL or not os.path.exists(path):
        return None
    try:
        with Image.open(path) as im:
            return extract_from_image(im)
    except Exception:
        return None


def capacity_bytes(pm: QPixmap) -> int:
    """这张图最多能藏多少字节文本。"""
    if pm is None or pm.isNull():
        return 0
    # 每像素 3 个可用通道，每字节 8 bit，再扣掉 12B 头
    return max(0, pm.width() * pm.height() * 3 // 8 - HEADER)


# --------------------------------------------------------------------- #
#  落盘
# --------------------------------------------------------------------- #
def save_pixmap(pm: QPixmap, path: str, text: str = "") -> str:
    """保存 QPixmap 到 path；text 非空则嵌入隐水印。

    返回**实际落盘路径**，失败返回 ""。
    ⚠️ 带水印时强制按 PNG 写（JPEG/BMP 会破坏 LSB），后缀会被改成 .png，
       所以调用方要用返回值而不是自己拼的路径去提示用户。
    """
    if pm is None or pm.isNull():
        return ""
    text = (text or "").strip()
    ext = os.path.splitext(path)[1].lower()

    if not text:
        # 无水印：走原始保存路径，格式完全按后缀
        return path if pm.save(path) else ""

    if not HAS_PIL:
        return ""
    if ext != ".png":
        path = os.path.splitext(path)[0] + ".png"
    img = pixmap_to_pil(pm)
    if img is None:
        return ""
    try:
        img = embed(img, text)
    except Exception:
        return ""
    try:
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        img.save(path, "PNG")
        return path if os.path.exists(path) else ""
    except Exception:
        return ""

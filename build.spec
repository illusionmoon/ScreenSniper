# -*- coding: utf-8 -*-
"""ScreenSniper 独立截图工具打包配置（PyInstaller onefile / windowed）。

用法（用项目自带的 venv，与任何其它工程无关）：
  .venv\\Scripts\\python.exe -m PyInstaller build.spec --noconfirm
产物：dist/ScreenSniper.exe（单文件，双击即用，常驻托盘）

体积优化：程序只用到 QtCore/QtGui/QtWidgets，但 PySide6 wheel 是全量包，
PyInstaller 会连带收集 Qml/Quick/Pdf/VirtualKeyboard/opengl32sw 等无用
组件（约 40MB）。这里对 a.binaries / a.datas 做白名单过滤，只保留
Widgets 程序必需的 Qt DLL、平台插件、图片格式插件和 VC 运行时。
"""
import os

HERE = os.getcwd()

block_cipher = None

# ---- 体积裁剪配置 -------------------------------------------------------
# 必需的 Qt 核心 DLL（其余 Qt6*.dll 全部丢弃）
KEEP_QT_DLLS = {"Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll"}

# 必需的 Qt 插件目录：平台后端、窗口样式、图片格式编解码
KEEP_PLUGIN_DIRS = {"platforms", "styles", "imageformats"}

# 平台后端只留 qwindows（桌面托盘工具不需要 offscreen/minimal/direct2d）
KEEP_PLATFORMS = {"qwindows.dll"}

# imageformats 只留常用格式（PNG 内建于 QtGui；截图工具用不到
# tiff/webp/icns/tga/wbmp，且 qsvg/qpdf 依赖被裁掉的 Qt6Svg/Qt6Pdf）
DROP_PLUGINS = {
    "qsvg.dll", "qpdf.dll", "qtiff.dll", "qwebp.dll", "qicns.dll",
    "qtga.dll", "qwbmp.dll",
}


def _norm(name):
    return name.replace("\\", "/")


def _base(name):
    return os.path.basename(_norm(name))


def _is_pyside_plugin(dest):
    p = _norm(dest).lower()
    return "pyside6/plugins/" in p or "pyside6\\plugins\\" in p


def _plugin_subdir(dest):
    p = _norm(dest)
    low = p.lower()
    idx = low.find("pyside6/plugins/")
    if idx == -1:
        return ""
    rest = p[idx + len("pyside6/plugins/"):]
    return rest.split("/")[0].lower()


def _keep_binary(dest):
    """返回 False 表示从包中剔除该二进制。"""
    b = _base(dest)
    if b == "opengl32sw.dll":          # 软件OpenGL后备渲染器，约20MB，桌面应用不需要
        return False
    if b.startswith("Qt6") and b not in KEEP_QT_DLLS:
        return False
    if _is_pyside_plugin(dest):
        sub = _plugin_subdir(dest)
        if sub not in KEEP_PLUGIN_DIRS:
            return False
        if sub == "platforms" and b.lower() not in KEEP_PLATFORMS:
            return False
        if b.lower() in DROP_PLUGINS:
            return False
    return True


def _keep_data(dest):
    p = _norm(dest).lower()
    if "pyside6/translations" in p or "pyside6\\translations" in p:
        return False                    # Qt 翻译文件，托盘工具用不到
    if "pyside6/qt.conf" in p or "pyside6\\qt.conf" in p:
        return False
    return True


def filter_toc(toc, keep_fn):
    """兼容 PyInstaller 6.x 的 3 元组 TOC (dest, src, typecode)。"""
    return [entry for entry in toc if keep_fn(entry[0])]
# ------------------------------------------------------------------------

a = Analysis(
    [os.path.join(HERE, "snip_app.py")],
    pathex=[HERE],
    binaries=[],
    datas=[],
    hiddenimports=[
        "editor", "effects", "watermark", "pinwin",
        "PIL", "PIL.Image", "PIL.ImageFilter",
        "PySide6.QtWidgets",
        "PySide6.QtGui",
        "PySide6.QtCore",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter", "unittest", "pydoc", "doctest",
        "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick",
        "PySide6.QtMultimedia", "PySide6.QtWebEngineCore",
        "PySide6.QtPdf", "PySide6.QtSvg", "PySide6.QtVirtualKeyboard",
        "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets",
        "PySide6.QtDBus", "PySide6.QtTest",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

# 应用白名单，剔除用不到的 Qt 组件
a.binaries = filter_toc(a.binaries, _keep_binary)
a.datas = filter_toc(a.datas, _keep_data)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="ScreenSniper",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,           # 托盘工具：无控制台窗口
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

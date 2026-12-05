# -*- coding: utf-8 -*-
"""exe 真打开验证：启动 dist/ScreenSniper.exe，枚举**真实 Windows 窗口标题**。

判定 OPEN_OK 的条件：
  1. 出现标题含 "ScreenSniper" 的窗口（主窗/编辑器都算）
  2. 不出现 "启动失败" / "崩溃" 对话框
  3. 进程还活着
  4. 没有生成新的 ScreenSniper_crash.log

用法：.venv\\Scripts\\python.exe -X utf8 verify_exe_open.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

import ctypes
import ctypes.wintypes as wt

HERE = os.path.dirname(os.path.abspath(__file__))
EXE = os.path.join(HERE, "dist", "ScreenSniper.exe")
CRASH = os.path.join(os.environ.get("TEMP", "/tmp"), "ScreenSniper_crash.log")

_user32 = ctypes.windll.user32
EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)


def list_windows():
    out = []

    def cb(hwnd, _):
        if _user32.IsWindowVisible(hwnd):
            n = _user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                _user32.GetWindowTextW(hwnd, buf, n + 1)
                if buf.value.strip():
                    out.append((int(hwnd), buf.value))
        return True

    _user32.EnumWindows(EnumWindowsProc(cb), 0)
    return out


def main() -> int:
    if not os.path.exists(EXE):
        print(f"[FAIL] 找不到 {EXE}")
        return 2
    if os.path.exists(CRASH):
        try:
            os.remove(CRASH)
        except Exception:
            pass

    print(f"launch {os.path.basename(EXE)}")
    p = subprocess.Popen([EXE])
    time.sleep(4.0)          # onefile 首次解压 + Qt 启动
    try:
        wins = list_windows()
        matched = [(h, t) for h, t in wins if "ScreenSniper" in t]
        print("匹配窗口:", matched)
        bad = [(h, t) for h, t in wins
               if ("启动失败" in t) or ("崩溃" in t)]
        print("异常窗口:", bad)
        alive = p.poll() is None
        crashed = os.path.exists(CRASH)
        if crashed:
            with open(CRASH, encoding="utf-8", errors="replace") as fh:
                print("崩溃日志:", fh.read()[-1500:])
        ok = bool(matched) and not bad and alive and not crashed
        print("[OPEN_OK]" if ok else "[OPEN_FAIL]")
        return 0 if ok else 1
    finally:
        try:
            p.terminate()
            p.wait(timeout=5)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())

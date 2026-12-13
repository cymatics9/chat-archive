#!/usr/bin/env python3
"""Persistent Win32 helper for HWND-isolated PrintWindow capture & WM_NCHITTEST checks."""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import io
import json
import sys
from pathlib import Path
from typing import Any

from PIL import Image, ImageStat

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
dwmapi = ctypes.windll.dwmapi

DWMWA_EXTENDED_FRAME_BOUNDS = 9
PW_RENDERFULLCONTENT = 2
DIB_RGB_COLORS = 0
BI_RGB = 0
WM_NCHITTEST = 0x0084
WM_NCLBUTTONDBLCLK = 0x00A3
HTCAPTION = 2


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def _makelparam(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def _capture_hwnd_image(hwnd: int) -> tuple[Image.Image | None, dict[str, Any]]:
    wrect = RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(wrect)):
        return None, {"error": "GetWindowRect failed"}
    full_w = wrect.right - wrect.left
    full_h = wrect.bottom - wrect.top
    if full_w <= 20 or full_h <= 20:
        return None, {"error": f"Invalid window rect {full_w}x{full_h}"}

    ext = RECT()
    dwm_ok = dwmapi.DwmGetWindowAttribute(
        hwnd,
        DWMWA_EXTENDED_FRAME_BOUNDS,
        ctypes.byref(ext),
        ctypes.sizeof(ext),
    )

    hdc_win = user32.GetWindowDC(hwnd)
    if not hdc_win:
        return None, {"error": "GetWindowDC failed"}
    hdc_mem = gdi32.CreateCompatibleDC(hdc_win)
    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = full_w
    bmi.bmiHeader.biHeight = -full_h  # top-down DIB
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB
    bits = ctypes.c_void_p()
    hbmp = gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
    old_obj = gdi32.SelectObject(hdc_mem, hbmp) if hbmp else None
    try:
        if not hbmp:
            return None, {"error": "CreateDIBSection failed"}
        ok = user32.PrintWindow(hwnd, hdc_mem, PW_RENDERFULLCONTENT)
        if not ok:
            return None, {"error": "PrintWindow failed"}
        buf_size = full_w * full_h * 4
        raw = ctypes.string_at(bits.value, buf_size)
        im = Image.frombuffer("RGBA", (full_w, full_h), raw, "raw", "BGRA", 0, 1).convert("RGB")
        if dwm_ok == 0:
            crop_l = max(0, ext.left - wrect.left)
            crop_t = max(0, ext.top - wrect.top)
            crop_r = min(full_w, ext.right - wrect.left)
            crop_b = min(full_h, ext.bottom - wrect.top)
            if crop_r - crop_l >= 200 and crop_b - crop_t >= 200:
                im = im.crop((crop_l, crop_t, crop_r, crop_b))
        stat = ImageStat.Stat(im.convert("L"))
        mean_luma = float(stat.mean[0])
        stddev = float(stat.stddev[0])
        return im, {
            "ok": stddev > 1.0,
            "width": im.width,
            "height": im.height,
            "mean_luma": round(mean_luma, 2),
            "stddev": round(stddev, 2),
            "rect": [int(wrect.left), int(wrect.top), int(wrect.right), int(wrect.bottom)],
        }
    finally:
        if old_obj:
            gdi32.SelectObject(hdc_mem, old_obj)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(hwnd, hdc_win)


def _handle_cmd(req: dict[str, Any]) -> dict[str, Any]:
    cmd = req.get("cmd")
    hwnd = int(req.get("hwnd") or 0)
    if cmd == "quit":
        return {"ok": True, "quit": True}

    if cmd == "capture_hwnd":
        im, meta = _capture_hwnd_image(hwnd)
        if im is None or not meta.get("ok"):
            return {"ok": False, **meta}
        out_png = req.get("out_png")
        if out_png:
            p = Path(out_png)
            p.parent.mkdir(parents=True, exist_ok=True)
            im.save(p, format="PNG")
            return {"ok": True, "path": str(p), **meta}
        if req.get("for_video"):
            stage_w = int(req.get("stage_w") or 0)
            stage_h = int(req.get("stage_h") or 0)
            if stage_w > 0 and stage_h > 0:
                # Composite strictly ONLY our window on a dark matte canvas so no host desktop leaks
                canvas = Image.new("RGB", (stage_w, stage_h), (12, 12, 12))
                wx, wy, wr, wb = meta["rect"]
                # Preserve visual position/scale inside stage
                scale = float(req.get("stage_scale") or 1.0)
                ox = int(req.get("stage_ox") or 0)
                oy = int(req.get("stage_oy") or 0)
                dx = max(0, min(stage_w - 60, int(round((wx - ox) * scale))))
                dy = max(0, min(stage_h - 60, int(round((wy - oy) * scale))))
                tw = max(40, int(round(im.width * scale)))
                th = max(40, int(round(im.height * scale)))
                if tw > stage_w:
                    ratio = stage_w / tw
                    tw = stage_w
                    th = max(40, int(round(th * ratio)))
                if th > stage_h:
                    ratio = stage_h / th
                    th = stage_h
                    tw = max(40, int(round(tw * ratio)))
                if dx + tw > stage_w:
                    dx = max(0, stage_w - tw)
                if dy + th > stage_h:
                    dy = max(0, stage_h - th)
                resized = im.resize((tw, th), Image.Resampling.LANCZOS)
                canvas.paste(resized, (dx, dy))
                out_im = canvas
            else:
                out_im = im
            buf = io.BytesIO()
            out_im.save(buf, format="JPEG", quality=82)
            return {
                "ok": True,
                "b64": base64.b64encode(buf.getvalue()).decode("ascii"),
                **meta,
            }
        return {"ok": True, **meta}

    if cmd == "nchittest":
        cx = int(round(float(req.get("client_x") or 0)))
        cy = int(round(float(req.get("client_y") or 0)))
        pt = POINT(cx, cy)
        user32.ClientToScreen(hwnd, ctypes.byref(pt))
        code = int(user32.SendMessageW(hwnd, WM_NCHITTEST, 0, _makelparam(pt.x, pt.y)))
        return {"ok": True, "code": code, "screen_x": int(pt.x), "screen_y": int(pt.y)}

    if cmd == "dblclick_caption":
        cx = int(round(float(req.get("client_x") or 0)))
        cy = int(round(float(req.get("client_y") or 0)))
        pt = POINT(cx, cy)
        user32.ClientToScreen(hwnd, ctypes.byref(pt))
        user32.PostMessageW(hwnd, WM_NCLBUTTONDBLCLK, HTCAPTION, _makelparam(pt.x, pt.y))
        return {"ok": True, "screen_x": int(pt.x), "screen_y": int(pt.y)}

    return {"ok": False, "error": f"Unknown cmd: {cmd}"}


def main() -> int:
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
            resp = _handle_cmd(req)
        except Exception as exc:
            resp = {"ok": False, "error": str(exc)}
        sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        if resp.get("quit"):
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

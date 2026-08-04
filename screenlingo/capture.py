from __future__ import annotations

import ctypes
import struct
import zlib
from dataclasses import dataclass
from ctypes import wintypes


SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
DIB_RGB_COLORS = 0
BI_RGB = 0
HALFTONE = 4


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


def _windows_gdi():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int

    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
    ]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
    gdi32.SelectObject.restype = wintypes.HANDLE
    gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    gdi32.SetStretchBltMode.argtypes = [wintypes.HDC, ctypes.c_int]
    gdi32.SetStretchBltMode.restype = ctypes.c_int
    gdi32.BitBlt.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
    ]
    gdi32.BitBlt.restype = wintypes.BOOL
    gdi32.StretchBlt.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
    ]
    gdi32.StretchBlt.restype = wintypes.BOOL
    return user32, gdi32


@dataclass(frozen=True)
class CapturedFrame:
    png: bytes
    width: int
    height: int
    signature: tuple[int, ...]


def _chunk(name: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data) & 0xFFFFFFFF)


def bgra_to_png(raw: bytes, width: int, height: int) -> bytes:
    pixels = bytearray(len(raw))
    pixels[0::4] = raw[2::4]
    pixels[1::4] = raw[1::4]
    pixels[2::4] = raw[0::4]
    pixels[3::4] = b"\xff" * (width * height)
    stride = width * 4
    scanlines = b"".join(b"\x00" + pixels[row * stride : (row + 1) * stride] for row in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(scanlines, 6)) + _chunk(b"IEND", b"")


def visual_signature(raw: bytes, width: int, height: int, cols: int = 64, rows: int = 36) -> tuple[int, ...]:
    values: list[int] = []
    for gy in range(rows):
        y = min(height - 1, int((gy + 0.5) * height / rows))
        for gx in range(cols):
            x = min(width - 1, int((gx + 0.5) * width / cols))
            offset = (y * width + x) * 4
            b, g, r = raw[offset : offset + 3]
            values.append((int(r) * 3 + int(g) * 6 + int(b)) // 10)
    return tuple(values)


def frame_difference(before: tuple[int, ...] | None, after: tuple[int, ...]) -> float:
    if before is None or len(before) != len(after):
        return 255.0
    differences = sorted((abs(a - b) for a, b in zip(before, after)), reverse=True)
    global_change = sum(differences) / max(1, len(differences))
    # Dialogue replacement is a small but high-contrast change. The global mean alone
    # misses it, while a short top-sample average still ignores one animated outlier.
    localized_count = min(5, len(differences))
    localized_change = sum(differences[:localized_count]) / localized_count * 0.2
    return max(global_change, localized_change)


def capture_region(x: int, y: int, width: int, height: int, max_dimension: int = 1600) -> CapturedFrame:
    if width < 2 or height < 2:
        raise ValueError("截图区域至少需要 2 x 2 像素")

    scale = min(1.0, max_dimension / max(width, height))
    out_width = max(2, round(width * scale))
    out_height = max(2, round(height * scale))

    user32, gdi32 = _windows_gdi()
    screen_dc = user32.GetDC(None)
    memory_dc = gdi32.CreateCompatibleDC(screen_dc)
    bits = ctypes.c_void_p()
    bmi = BITMAPINFO()
    bmi.bmiHeader = BITMAPINFOHEADER(
        ctypes.sizeof(BITMAPINFOHEADER), out_width, -out_height, 1, 32, BI_RGB,
        out_width * out_height * 4, 0, 0, 0, 0
    )
    bitmap = gdi32.CreateDIBSection(screen_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
    if not bitmap:
        user32.ReleaseDC(None, screen_dc)
        gdi32.DeleteDC(memory_dc)
        raise OSError("创建屏幕截图缓冲区失败")

    old_object = gdi32.SelectObject(memory_dc, bitmap)
    try:
        if out_width == width and out_height == height:
            ok = gdi32.BitBlt(memory_dc, 0, 0, out_width, out_height, screen_dc, x, y, SRCCOPY | CAPTUREBLT)
        else:
            gdi32.SetStretchBltMode(memory_dc, HALFTONE)
            ok = gdi32.StretchBlt(
                memory_dc, 0, 0, out_width, out_height,
                screen_dc, x, y, width, height, SRCCOPY | CAPTUREBLT
            )
        if not ok:
            error = ctypes.get_last_error()
            raise OSError(error, f"读取屏幕像素失败（screen_dc={screen_dc!r}, memory_dc={memory_dc!r}）")
        raw = ctypes.string_at(bits, out_width * out_height * 4)
    finally:
        gdi32.SelectObject(memory_dc, old_object)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory_dc)
        user32.ReleaseDC(None, screen_dc)

    return CapturedFrame(
        png=bgra_to_png(raw, out_width, out_height),
        width=out_width,
        height=out_height,
        signature=visual_signature(raw, out_width, out_height),
    )

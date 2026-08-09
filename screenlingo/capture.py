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


@dataclass(frozen=True)
class WindowRegion:
    hwnd: int
    title: str
    process_name: str
    x: int
    y: int
    width: int
    height: int


def _window_api():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetClientRect.restype = wintypes.BOOL
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ClientToScreen.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    return user32


def window_title(hwnd: int) -> str:
    if not hwnd:
        return ""
    user32 = _window_api()
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, len(buffer))
    return buffer.value.strip()


def window_process_name(hwnd: int) -> str:
    if not hwnd:
        return ""
    user32 = _window_api()
    process_id = wintypes.DWORD()
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
    if not process_id.value:
        return ""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    process = kernel32.OpenProcess(0x1000, False, process_id.value)
    if not process:
        return ""
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
            return ""
        return buffer.value.replace("/", "\\").rsplit("\\", 1)[-1].casefold()
    finally:
        kernel32.CloseHandle(process)


def window_client_region(hwnd: int) -> WindowRegion | None:
    """Return a visible, restored window's client area in physical screen pixels."""
    if not hwnd:
        return None
    user32 = _window_api()
    if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
        return None
    rect = wintypes.RECT()
    origin = wintypes.POINT(0, 0)
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
        return None
    width, height = rect.right - rect.left, rect.bottom - rect.top
    title = window_title(hwnd)
    if width < 2 or height < 2 or not title:
        return None
    return WindowRegion(
        int(hwnd), title, window_process_name(hwnd),
        origin.x, origin.y, width, height,
    )


def foreground_window_region() -> WindowRegion | None:
    return window_client_region(int(_window_api().GetForegroundWindow() or 0))


def find_window_region(
    title: str, preferred_hwnd: int = 0, process_name: str = ""
) -> WindowRegion | None:
    """Resolve a previously bound game window after moves, resize, or app restart."""
    wanted = title.strip()
    wanted_process = process_name.strip().casefold()
    if not wanted and not wanted_process:
        return None
    preferred = window_client_region(preferred_hwnd)
    if preferred is not None and (
        preferred.title == wanted
        or (wanted_process and preferred.process_name == wanted_process)
    ):
        return preferred

    user32 = _window_api()
    exact_matches: list[WindowRegion] = []
    process_matches: list[WindowRegion] = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd, _lparam):
        candidate_title = window_title(hwnd)
        if wanted and candidate_title == wanted:
            region = window_client_region(int(hwnd))
            if region is not None:
                exact_matches.append(region)
                return False
        elif wanted_process:
            region = window_client_region(int(hwnd))
            if region is not None:
                if region.process_name == wanted_process:
                    process_matches.append(region)
        return True

    callback = callback_type(visit)
    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.EnumWindows(callback, 0)
    if exact_matches:
        return exact_matches[0]
    return process_matches[0] if process_matches else None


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
    """Return a compact tile signature that still sees thin dialogue glyphs.

    A single center pixel per tile can miss a whole new subtitle even at 64x36.
    Sampling a 3x3 grid inside each tile stays inexpensive but makes narrow text
    strokes contribute without reacting to one isolated animated pixel.
    """
    values: list[int] = []
    for gy in range(rows):
        for gx in range(cols):
            luminance = 0
            for sy in (0.2, 0.5, 0.8):
                y = min(height - 1, int((gy + sy) * height / rows))
                for sx in (0.2, 0.5, 0.8):
                    x = min(width - 1, int((gx + sx) * width / cols))
                    offset = (y * width + x) * 4
                    b, g, r = raw[offset : offset + 3]
                    luminance += (int(r) * 3 + int(g) * 6 + int(b)) // 10
            values.append(luminance // 9)
    return tuple(values)


def frame_difference(before: tuple[int, ...] | None, after: tuple[int, ...]) -> float:
    if before is None or len(before) != len(after):
        return 255.0
    differences = sorted((abs(a - b) for a, b in zip(before, after)), reverse=True)
    global_change = sum(differences) / max(1, len(differences))
    # Dialogue replacement is a small but distributed high-contrast change. Ignore
    # the strongest sample (often a blinking cursor or particle), then measure the
    # next few tiles. This still catches thin VN glyphs without letting one animated
    # pixel trigger an OCR/API request.
    localized = differences[1:9]
    localized_change = (
        sum(localized) / len(localized) * 0.5
        if localized else 0.0
    )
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

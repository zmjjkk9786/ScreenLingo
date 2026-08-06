from __future__ import annotations

import ctypes
import math
import os
import tkinter as tk
from ctypes import wintypes

from .translator import TranslationResult


TRANSPARENT_COLOR = "#010203"
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x20
WS_EX_TOOLWINDOW = 0x80
WS_EX_LAYERED = 0x80000
WS_EX_NOACTIVATE = 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x11


class TranslationOverlay:
    def __init__(self, root: tk.Tk):
        self.window = tk.Toplevel(root)
        self.window.title("ScreenLingo 字幕")
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.configure(bg=TRANSPARENT_COLOR)
        self.window.attributes("-topmost", True)
        self.window.attributes("-transparentcolor", TRANSPARENT_COLOR)
        self.canvas = tk.Canvas(self.window, bg=TRANSPARENT_COLOR, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.region = (0, 0, 2, 2)
        self.drag_mode = False
        self._drag_start = None
        self._drag_geometry = None
        self._display_mode = None
        self._scroll_text_item = None
        self._scroll_thumb = None
        self._scroll_origin_y = 12.0
        self._scroll_end_y = 12.0
        self._scroll_track = (0, 0, 0, 0)
        self._scroll_thumb_height = 0
        self._scrollbar_drag = False
        self.canvas.bind("<ButtonPress-1>", self._begin_drag)
        self.canvas.bind("<B1-Motion>", self._move_drag)
        self.canvas.bind("<ButtonRelease-1>", self._end_drag)
        self.canvas.bind("<MouseWheel>", self._on_mousewheel)
        self.canvas.bind("<Motion>", self._update_cursor)

    def set_region(self, x: int, y: int, width: int, height: int) -> None:
        self.region = (x, y, width, height)
        self._drag_geometry = None
        self._display_mode = None
        self._set_geometry(x, y, width, height)

    def _set_geometry(self, x: int, y: int, width: int, height: int) -> None:
        self.window.geometry(f"{width}x{height}{x:+d}{y:+d}")
        self.window.update_idletasks()
        self._make_click_through(not self.drag_mode)

    @staticmethod
    def _fit_font_size(text: str, width: int, height: int, maximum: int) -> int:
        usable_width = max(12, width - 12)
        usable_height = max(10, height - 8)
        paragraphs = text.splitlines() or [text]
        for size in range(maximum, 7, -1):
            capacity = max(1.0, usable_width / (size * 1.33))
            lines = 0
            for paragraph in paragraphs:
                units = sum(1.0 if ord(char) > 255 else 0.58 for char in paragraph)
                lines += max(1, math.ceil(units / capacity))
            if lines * size * 1.55 <= usable_height:
                return size
        return 8

    @staticmethod
    def _truncate_to_box(text: str, width: int, height: int, font_size: int) -> str:
        usable_width = max(12, width - 12)
        usable_height = max(8, height - 8)
        line_capacity = max(1.0, usable_width / (font_size * 1.33))
        line_count = max(1, math.floor(usable_height / (font_size * 1.55)))
        unit_limit = line_capacity * line_count
        total_units = sum(1.0 if ord(char) > 255 else 0.58 for char in text)
        if total_units <= unit_limit:
            return text
        clipped: list[str] = []
        used = 0.0
        ellipsis_units = 1.0
        for char in text:
            units = 1.0 if ord(char) > 255 else 0.58
            if used + units + ellipsis_units > unit_limit:
                break
            clipped.append(char)
            used += units
        return "".join(clipped).rstrip() + "…"

    def _begin_drag(self, event):
        if not self.drag_mode:
            return
        if self._scroll_text_item is not None and getattr(event, "x", -1) >= self._scroll_track[0] - 8:
            self._scrollbar_drag = True
            self._scrollbar_to_pointer(getattr(event, "y", self._scroll_track[1]))
            self.window.configure(cursor="sb_v_double_arrow")
            return "break"
        self._drag_start = (event.x_root, event.y_root, self.window.winfo_x(), self.window.winfo_y())
        self.window.configure(cursor="fleur")
        return "break"

    def _move_drag(self, event):
        if not self.drag_mode:
            return
        if self._scrollbar_drag:
            self._scrollbar_to_pointer(getattr(event, "y", self._scroll_track[1]))
            return "break"
        if self._drag_start is None:
            return
        start_x, start_y, origin_x, origin_y = self._drag_start
        x = origin_x + event.x_root - start_x
        y = origin_y + event.y_root - start_y
        width = max(2, self.window.winfo_width())
        height = max(2, self.window.winfo_height())
        self.window.geometry(f"{width}x{height}{x:+d}{y:+d}")
        self._drag_geometry = (x, y, width, height)
        return "break"

    def _end_drag(self, _event):
        self._drag_start = None
        self._scrollbar_drag = False
        if self.drag_mode:
            self.window.configure(cursor="fleur")
        return "break"

    def _clip_canvas_text(self, item: int, text: str, bottom: int) -> str:
        bbox = self.canvas.bbox(item)
        if bbox is None or bbox[3] <= bottom:
            return text
        low, high = 1, len(text)
        best = "…"
        while low <= high:
            middle = (low + high) // 2
            candidate = text[:middle].rstrip() + "…"
            self.canvas.itemconfigure(item, text=candidate)
            bbox = self.canvas.bbox(item)
            if bbox is not None and bbox[3] <= bottom:
                best = candidate
                low = middle + 1
            else:
                high = middle - 1
        self.canvas.itemconfigure(item, text=best)
        return best

    @staticmethod
    def _subtitle_text(result: TranslationResult) -> str:
        return "\n\n".join(
            segment.translation.strip()
            for segment in result.segments
            if segment.translation.strip()
        )

    def _cancel_scroll(self) -> None:
        self._scroll_text_item = None
        self._scroll_thumb = None
        self._scrollbar_drag = False

    def _start_subtitle_scroll(self, text_item: int, width: int, height: int) -> None:
        self.window.update_idletasks()
        bbox = self.canvas.bbox(text_item)
        viewport_top, viewport_bottom = 12, height - 12
        if bbox is None or bbox[3] <= viewport_bottom:
            return

        overflow = bbox[3] - viewport_bottom
        self._scroll_text_item = text_item
        self._scroll_origin_y = float(viewport_top)
        self._scroll_end_y = float(viewport_top - overflow)
        track_top, track_bottom = 12, height - 12
        track_left, track_right = width - 10, width - 6
        self._scroll_track = (track_left, track_top, track_right, track_bottom)
        self.canvas.create_rectangle(
            track_left, track_top, track_right, track_bottom,
            fill="#334155", outline="",
        )
        content_height = max(1, bbox[3] - bbox[1])
        viewport_height = max(1, viewport_bottom - viewport_top)
        self._scroll_thumb_height = max(
            20, min(viewport_height, round(viewport_height * viewport_height / content_height))
        )
        self._scroll_thumb = self.canvas.create_rectangle(
            track_left, track_top, track_right, track_top + self._scroll_thumb_height,
            fill="#94a3b8", outline="",
        )

    def _scroll_to_y(self, requested_y: float) -> None:
        item = self._scroll_text_item
        if item is None:
            return
        coords = self.canvas.coords(item)
        if len(coords) < 2:
            return
        current_y = min(self._scroll_origin_y, max(self._scroll_end_y, float(requested_y)))
        self.canvas.coords(item, coords[0], current_y)
        self._update_scroll_thumb(current_y)

    def _on_mousewheel(self, event):
        if self._scroll_text_item is None:
            return
        self._scroll_by_delta(getattr(event, "delta", 0))
        return "break"

    def _scroll_by_delta(self, delta: int) -> None:
        if self._scroll_text_item is None or not delta:
            return
        coords = self.canvas.coords(self._scroll_text_item)
        if len(coords) < 2:
            return
        direction = 1 if delta > 0 else -1
        self._scroll_to_y(float(coords[1]) + direction * 48.0)

    def scroll_at(self, screen_x: int, screen_y: int, delta: int) -> bool:
        """Scroll a click-through subtitle when the pointer is over its window."""
        if (
            self.drag_mode
            or self._display_mode != "底部字幕"
            or self._scroll_text_item is None
            or self.window.state() == "withdrawn"
        ):
            return False
        left, top = self.window.winfo_x(), self.window.winfo_y()
        right = left + self.window.winfo_width()
        bottom = top + self.window.winfo_height()
        if not (left <= screen_x < right and top <= screen_y < bottom):
            return False
        self._scroll_by_delta(delta)
        return True

    def _scrollbar_to_pointer(self, pointer_y: float) -> None:
        left, top, right, bottom = self._scroll_track
        available = max(1.0, bottom - top - self._scroll_thumb_height)
        progress = min(1.0, max(0.0, (float(pointer_y) - top - self._scroll_thumb_height / 2) / available))
        target_y = self._scroll_origin_y - progress * (self._scroll_origin_y - self._scroll_end_y)
        self._scroll_to_y(target_y)

    def _update_cursor(self, event) -> None:
        if not self.drag_mode:
            return
        cursor = "sb_v_double_arrow" if (
            self._scroll_text_item is not None and event.x >= self._scroll_track[0] - 8
        ) else "fleur"
        self.window.configure(cursor=cursor)

    def _update_scroll_thumb(self, current_y: float) -> None:
        if self._scroll_thumb is None:
            return
        left, top, right, bottom = self._scroll_track
        distance = max(1.0, self._scroll_origin_y - self._scroll_end_y)
        progress = min(1.0, max(0.0, (self._scroll_origin_y - current_y) / distance))
        available = max(0, bottom - top - self._scroll_thumb_height)
        thumb_top = top + available * progress
        self.canvas.coords(
            self._scroll_thumb, left, thumb_top, right, thumb_top + self._scroll_thumb_height
        )

    def toggle_drag_mode(self) -> bool:
        self.drag_mode = not self.drag_mode
        if self.drag_mode:
            if self._display_mode and self.window.state() == "withdrawn":
                self.window.deiconify()
            self.window.configure(cursor="fleur")
            self.window.lift()
        else:
            self.window.configure(cursor="")
        self._make_click_through(not self.drag_mode)
        return self.drag_mode

    def _geometry_for_mode(self, mode: str, font_size: int) -> tuple[int, int, int, int]:
        if self._drag_geometry is not None and self._display_mode == mode:
            return self._drag_geometry
        self._drag_geometry = None
        self._display_mode = mode
        if mode == "底部字幕":
            return self._subtitle_geometry(font_size)
        return self.region

    def _subtitle_geometry(self, font_size: int) -> tuple[int, int, int, int]:
        x, y, width, height = self.region
        user32 = ctypes.windll.user32
        vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
        vw, vh = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
        bar_width = min(max(480, round(width * 0.78)), min(960, vw - 24))
        bar_height = max(112, min(160, font_size * 4 + 32))
        bar_x = max(vx + 8, min(x + (width - bar_width) // 2, vx + vw - bar_width - 8))
        if y + height + 8 + bar_height <= vy + vh:
            bar_y = y + height + 8
        elif y - bar_height - 8 >= vy:
            bar_y = y - bar_height - 8
        else:
            bar_y = max(vy + 8, min(y + height - bar_height - 12, vy + vh - bar_height - 8))
        return bar_x, bar_y, bar_width, bar_height

    def _make_click_through(self, enabled: bool = True) -> None:
        try:
            hwnd = self.window.winfo_id()
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
            user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
            style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
            style |= WS_EX_TOOLWINDOW
            if enabled:
                style |= WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
            else:
                style &= ~(WS_EX_TRANSPARENT | WS_EX_NOACTIVATE)
            user32.SetWindowLongPtrW(
                hwnd, GWL_EXSTYLE,
                style,
            )
            if os.environ.get("SCREENLINGO_ALLOW_OVERLAY_CAPTURE") != "1":
                user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
        except (AttributeError, OSError):
            pass

    def clear(self) -> None:
        self._cancel_scroll()
        self.canvas.delete("all")

    def hide(self) -> None:
        self._cancel_scroll()
        self.window.withdraw()

    def intersects_region(self, x: int, y: int, width: int, height: int) -> bool:
        if self.window.state() == "withdrawn":
            return False
        left, top = self.window.winfo_x(), self.window.winfo_y()
        right = left + self.window.winfo_width()
        bottom = top + self.window.winfo_height()
        return left < x + width and right > x and top < y + height and bottom > y

    def show_result(self, result: TranslationResult, mode: str, font_size: int) -> None:
        self.clear()
        subtitle_scroll = None
        if mode == "底部字幕":
            text = self._subtitle_text(result)
            if text:
                bar_x, bar_y, width, height = self._geometry_for_mode(mode, font_size)
                self._set_geometry(bar_x, bar_y, width, height)
                self.canvas.create_rectangle(1, 1, width - 2, height - 2, fill="#111827", outline="#64748b", width=1)
                fitted = max(14, min(font_size, 22))
                text_item = self.canvas.create_text(
                    (width - 20) // 2, 12, text=text, fill="#f8fafc", anchor="n",
                    font=("Microsoft YaHei UI", fitted, "normal"), width=width - 52, justify="center",
                )
                subtitle_scroll = (text_item, width, height)
        else:
            x, y, width, height = self._geometry_for_mode(mode, font_size)
            self._set_geometry(x, y, width, height)
            for segment in sorted(result.segments, key=lambda item: (item.y, item.x)):
                x1 = round(segment.x * width / 1000)
                y1 = round(segment.y * height / 1000)
                x2 = round((segment.x + segment.width) * width / 1000)
                y2 = round((segment.y + segment.height) * height / 1000)
                x1, y1 = max(0, x1), max(0, y1)
                x2, y2 = min(width, x2), min(height, y2)
                box_width, box_height = x2 - x1, y2 - y1
                if box_width < 24 or box_height < 10:
                    continue
                fitted = self._fit_font_size(segment.translation, box_width, box_height, font_size)
                visible_text = self._truncate_to_box(
                    segment.translation, box_width, box_height, fitted
                )
                self.canvas.create_rectangle(x1, y1, x2, y2, fill="#111827", outline="#475569", width=1)
                self.canvas.create_text(
                    x1 + 6, y1 + 4, text=visible_text, fill="#f8fafc", anchor="nw",
                    font=("Microsoft YaHei UI", fitted, "normal"), width=max(12, box_width - 12), justify="left",
                )
        if result.segments:
            self.window.deiconify()
            self.window.lift()
            self._make_click_through(not self.drag_mode)
            if subtitle_scroll is not None:
                self._start_subtitle_scroll(*subtitle_scroll)
        else:
            self.hide()


class GlobalHotkeys:
    WM_MOUSEWHEEL = 0x020A
    WM_KEYDOWN = 0x0100
    WM_KEYUP = 0x0101
    WM_SYSKEYDOWN = 0x0104
    WM_SYSKEYUP = 0x0105
    WM_QUIT = 0x0012
    WH_KEYBOARD_LL = 13
    WH_MOUSE_LL = 14

    def __init__(
        self, root: tk.Tk, on_toggle, on_capture, on_move, on_visibility,
        on_scroll=None,
        on_registration=None,
    ):
        self.root = root
        self.on_toggle = on_toggle
        self.on_capture = on_capture
        self.on_move = on_move
        self.on_visibility = on_visibility
        self.on_scroll = on_scroll
        self.on_registration = on_registration
        self.thread_id = 0
        self._thread = None
        self._mouse_hook = None
        self._mouse_proc = None
        self._keyboard_hook = None
        self._keyboard_proc = None
        self._pressed_hotkeys: set[int] = set()
        self._hook_error = 0

    def start(self) -> None:
        import threading
        self._thread = threading.Thread(target=self._run, daemon=True, name="screenlingo-hotkeys")
        self._thread.start()

    def _run(self) -> None:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        self.thread_id = kernel32.GetCurrentThreadId()
        failures: list[tuple[str, int]] = []
        module = kernel32.GetModuleHandleW(None)

        class KeyboardHookData(ctypes.Structure):
            _fields_ = (
                ("vkCode", wintypes.DWORD),
                ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("extraInfo", ctypes.c_size_t),
            )

        keyboard_proc_type = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
        )
        user32.SetWindowsHookExW.argtypes = (
            ctypes.c_int, ctypes.c_void_p, wintypes.HINSTANCE, wintypes.DWORD
        )
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = (
            wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
        )
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.UnhookWindowsHookEx.argtypes = (wintypes.HHOOK,)
        user32.UnhookWindowsHookEx.restype = wintypes.BOOL
        callbacks = {
            0x77: self.on_toggle,
            0x78: self.on_capture,
            0x79: self.on_move,
            0x7A: self.on_visibility,
        }

        def keyboard_proc(code, message, data_pointer):
            if code >= 0:
                data = ctypes.cast(data_pointer, ctypes.POINTER(KeyboardHookData)).contents
                virtual_key = int(data.vkCode)
                if virtual_key in callbacks:
                    if message in (self.WM_KEYDOWN, self.WM_SYSKEYDOWN):
                        if virtual_key not in self._pressed_hotkeys:
                            self._pressed_hotkeys.add(virtual_key)
                            try:
                                self.root.after(0, callbacks[virtual_key])
                            except (RuntimeError, tk.TclError):
                                pass
                        return 1
                    if message in (self.WM_KEYUP, self.WM_SYSKEYUP):
                        self._pressed_hotkeys.discard(virtual_key)
                        return 1
            return user32.CallNextHookEx(self._keyboard_hook, code, message, data_pointer)

        self._keyboard_proc = keyboard_proc_type(keyboard_proc)
        ctypes.set_last_error(0)
        self._keyboard_hook = user32.SetWindowsHookExW(
            self.WH_KEYBOARD_LL, self._keyboard_proc, module, 0
        )
        if not self._keyboard_hook:
            failures.append(("F8/F9/F10/F11", ctypes.get_last_error()))
        if self.on_scroll is not None:
            class MouseHookData(ctypes.Structure):
                _fields_ = (
                    ("pt", wintypes.POINT),
                    ("mouseData", wintypes.DWORD),
                    ("flags", wintypes.DWORD),
                    ("time", wintypes.DWORD),
                    ("extraInfo", ctypes.c_size_t),
                )

            mouse_proc_type = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
            )
            def mouse_proc(code, message, data_pointer):
                if code >= 0 and message == self.WM_MOUSEWHEEL:
                    data = ctypes.cast(data_pointer, ctypes.POINTER(MouseHookData)).contents
                    delta = (int(data.mouseData) >> 16) & 0xFFFF
                    if delta >= 0x8000:
                        delta -= 0x10000
                    try:
                        self.root.after(
                            0,
                            lambda x=data.pt.x, y=data.pt.y, amount=delta: self.on_scroll(
                                x, y, amount
                            ),
                        )
                    except (RuntimeError, tk.TclError):
                        pass
                return user32.CallNextHookEx(self._mouse_hook, code, message, data_pointer)

            self._mouse_proc = mouse_proc_type(mouse_proc)
            self._mouse_hook = user32.SetWindowsHookExW(
                self.WH_MOUSE_LL, self._mouse_proc, module, 0
            )
            if not self._mouse_hook:
                self._hook_error = ctypes.get_last_error()
        if self.on_registration is not None:
            try:
                self.root.after(0, lambda items=tuple(failures): self.on_registration(items))
            except (RuntimeError, tk.TclError):
                pass
        message = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                pass
        finally:
            if self._keyboard_hook:
                user32.UnhookWindowsHookEx(self._keyboard_hook)
                self._keyboard_hook = None
            if self._mouse_hook:
                user32.UnhookWindowsHookEx(self._mouse_hook)
                self._mouse_hook = None
            self._pressed_hotkeys.clear()

    def stop(self) -> None:
        if self.thread_id:
            ctypes.windll.user32.PostThreadMessageW(self.thread_id, self.WM_QUIT, 0, 0)

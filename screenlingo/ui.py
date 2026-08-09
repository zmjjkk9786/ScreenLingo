from __future__ import annotations

import ctypes
import queue
import re
import threading
import time
import tkinter as tk
from collections import OrderedDict
from dataclasses import replace
from difflib import SequenceMatcher
from tkinter import messagebox, ttk

from . import __version__
from .capture import (
    capture_region,
    find_window_region,
    foreground_window_region,
    frame_difference,
)
from .config import AppConfig, api_key_from_environment, protect_api_key
from .local_ocr import (
    LocalOCREngine,
    normalized_focus_box,
    pixel_focus_box,
)
from .overlay import GlobalHotkeys, TranslationOverlay
from .translator import MockTranslator, Segment, TranslationResult, VisionTranslator


LANGUAGES = ("English", "简体中文", "繁體中文", "日本語", "한국어", "Español", "Français", "Deutsch", "Português")
NETWORK_MODES = ("自动（代理失败后直连）", "直连（忽略系统代理）", "手动代理")
DIRECT_NETWORK_MODE = "直连（忽略系统代理）"
ERROR_ALREADY_EXISTS = 183
INSTANCE_MUTEX_NAME = "Local\\ScreenLingo.SingleInstance.v1"
CACHE_LIMIT = 32
TOGGLE_HOTKEY = "F8"
CAPTURE_HOTKEY = "F9"
MOVE_HOTKEY = "F10"
OVERLAY_HOTKEY = "F11"
MAX_AUTOMATIC_FAILURES = 2
STABILITY_POLL_SECONDS = 0.08
STABILITY_MAX_POLLS = 6
STABILITY_REQUIRED_POLLS = 2
STARTUP_CONNECTION_TIMEOUT = 5.0
AUTO_MINIMIZE_SETTLE_MS = 500


def acquire_instance_mutex():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool
    handle = kernel32.CreateMutexW(None, False, INSTANCE_MUTEX_NAME)
    if not handle:
        raise OSError(ctypes.get_last_error(), "无法创建单实例锁")
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle


def release_instance_mutex(handle) -> None:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool
    kernel32.CloseHandle(handle)


def enable_dpi_awareness() -> None:
    """Keep Tk window coordinates aligned with physical GDI capture pixels."""
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # Per-monitor V2
            return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # Per-monitor aware
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def capture_decision(running: bool, busy: bool, last_result_empty: bool, elapsed: float, interval: float):
    if not running or busy:
        return None
    return False if elapsed >= interval else None


def effective_visual_model(api_base: str, selected: str) -> str:
    return selected.strip()


def effective_interval(requested: float, cost_saver: bool, low_latency: bool = False) -> float:
    # Frame comparison is local and consumes no API tokens. Cost saving is handled
    # by change detection, caching, image size, and response limits.
    return max(0.25, requested)


def force_on_realtime_start(has_translation: bool, last_signature) -> bool:
    return not has_translation or last_signature is None


def startup_connection_warmup_allowed(
    api_key: str, mock_mode: bool, network_mode: str
) -> bool:
    """Warm only a reusable direct connection when credentials are available."""
    return bool(api_key.strip()) and not mock_mode and network_mode == DIRECT_NETWORK_MODE


def restore_foreground_window(hwnd: int, user32=None) -> bool:
    """Return focus to a validated bound game after the control panel minimizes."""
    if not hwnd:
        return False
    api = user32 or ctypes.WinDLL("user32", use_last_error=True)
    if not api.IsWindow(hwnd):
        return False
    if api.IsIconic(hwnd):
        api.ShowWindow(hwnd, 9)  # SW_RESTORE
    return bool(api.SetForegroundWindow(hwnd))


def request_result_is_stale(request_signature, current_signature, threshold: float) -> bool:
    return frame_difference(request_signature, current_signature) >= threshold


def signature_after_change_check(
    previous_signature, current_signature, force: bool,
    difference: float, threshold: float,
):
    """Do not let sub-threshold typewriter steps move the change baseline."""
    if previous_signature is not None and not force and difference < threshold:
        return previous_signature
    return current_signature


def ocr_focus_for_request(
    normalized_focus, image_width: int, image_height: int,
    use_window_capture: bool, low_latency: bool, force: bool,
):
    """A manual/initial force capture must rescan the complete game window."""
    if force or not use_window_capture or not low_latency:
        return None
    return pixel_focus_box(normalized_focus, image_width, image_height)


def retain_previous_translation_on_empty(
    running: bool, has_translation: bool, result
) -> bool:
    """Keep useful subtitles visible across brief VN transition frames."""
    return running and has_translation and not bool(result.segments)


def stale_text_result_can_be_shown(
    result, elapsed_ms: int, local_ocr: bool, low_latency: bool
) -> bool:
    """Permit a short one-line lag instead of a blank realtime overlay."""
    return bool(
        local_ocr and low_latency and result.segments
        and 0 <= elapsed_ms <= 4000
    )


def effective_image_dimension(configured: int, cost_saver: bool, low_latency: bool = False) -> int:
    if low_latency:
        return min(configured, 960)
    return min(configured, 1280) if cost_saver else configured


def effective_request_timeout(low_latency: bool) -> float:
    # A realtime overlay cannot leave the user waiting for the transport's usual
    # 45-second default. Fifteen seconds still covers a cold model start while
    # allowing the automatic recovery loop to take over promptly.
    return 15.0 if low_latency else 30.0


def lru_get(cache: OrderedDict, key):
    value = cache.get(key)
    if value is not None:
        cache.move_to_end(key)
    return value


def lru_put(cache: OrderedDict, key, value, limit: int = CACHE_LIMIT) -> None:
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > limit:
        cache.popitem(last=False)


def frame_cache_allowed(local_ocr: bool, mock_mode: bool) -> bool:
    """OCR text is the reliable cache key; sparse frame signatures are not."""
    return not local_ocr or mock_mode


def normalize_ocr_text(text: str) -> str:
    return re.sub(r"[\s.…⋯·]+", "", text).casefold()


def ocr_text_is_jitter(previous: str, current: str) -> bool:
    before, after = normalize_ocr_text(previous), normalize_ocr_text(current)
    if not before or not after:
        return False
    if before == after:
        return True
    if min(len(before), len(after)) < 8 or abs(len(before) - len(after)) > 1:
        return False
    return SequenceMatcher(None, before, after, autojunk=False).ratio() >= 0.96


def focused_ocr_needs_full_scan(
    lines, previous_text: str, frame_change: float, change_threshold: float
) -> bool:
    """Retry the full frame when a focused pass may only see stale dialogue."""
    if not lines:
        return True
    current_text = "\n".join(line.text.strip() for line in lines if line.text.strip())
    return bool(
        previous_text
        and frame_change >= change_threshold
        and ocr_text_is_jitter(previous_text, current_text)
    )


def wait_for_stable_frame(capture, first_frame, threshold: float, sleep=time.sleep):
    """Wait briefly for typewriter text to settle before paying for OCR/API work."""
    frame = first_frame
    waited_ms = 0
    stable_polls = 0
    stability_threshold = max(0.8, min(2.0, threshold * 0.12))
    for _ in range(STABILITY_MAX_POLLS):
        sleep(STABILITY_POLL_SECONDS)
        waited_ms += round(STABILITY_POLL_SECONDS * 1000)
        newer = capture()
        difference = frame_difference(frame.signature, newer.signature)
        frame = newer
        if difference < stability_threshold:
            stable_polls += 1
            if stable_polls >= STABILITY_REQUIRED_POLLS:
                break
        else:
            stable_polls = 0
    return frame, waited_ms


class RegionSelector:
    def __init__(self, root: tk.Tk, on_selected):
        user32 = ctypes.windll.user32
        self.vx = user32.GetSystemMetrics(76)
        self.vy = user32.GetSystemMetrics(77)
        self.vw = user32.GetSystemMetrics(78)
        self.vh = user32.GetSystemMetrics(79)
        self.on_selected = on_selected
        self.start_point = None
        self.rect = None
        self.window = tk.Toplevel(root)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.attributes("-alpha", 0.34)
        self.window.geometry(f"{self.vw}x{self.vh}{self.vx:+d}{self.vy:+d}")
        self.canvas = tk.Canvas(self.window, bg="#07100e", cursor="cross", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_text(
            self.vw // 2, 44, text="拖动选择需要翻译的游戏区域 · Esc 取消",
            fill="white", font=("Microsoft YaHei UI", 18, "bold"),
        )
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.window.bind("<Escape>", lambda _: self.window.destroy())
        self.window.focus_force()

    def _press(self, event) -> None:
        self.start_point = (event.x, event.y)
        if self.rect:
            self.canvas.delete(self.rect)
        self.rect = self.canvas.create_rectangle(event.x, event.y, event.x, event.y, outline="#46d6b3", width=3)

    def _drag(self, event) -> None:
        if self.start_point and self.rect:
            self.canvas.coords(self.rect, self.start_point[0], self.start_point[1], event.x, event.y)

    def _release(self, event) -> None:
        if not self.start_point:
            return
        x1, y1 = self.start_point
        x2, y2 = event.x, event.y
        left, top = min(x1, x2), min(y1, y2)
        width, height = abs(x2 - x1), abs(y2 - y1)
        if width >= 80 and height >= 60:
            self.window.destroy()
            self.on_selected(self.vx + left, self.vy + top, width, height)


class ScreenLingoApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"ScreenLingo {__version__} · 实时画面翻译")
        self.root.geometry("760x850")
        self.root.minsize(700, 820)
        self.config = AppConfig.load()
        self.running = False
        self.busy = False
        self.connection_busy = False
        self.last_signature = None
        self.last_request_at = 0.0
        self.last_result_empty = False
        self.has_translation = False
        self.last_result = None
        self.last_ocr_source = ""
        self.last_success_status = ""
        self.ocr_focus_box = None
        self.overlay_visible = True
        self.capture_advanced_visible = False
        self.bound_window_handle = 0
        self.translation_cache: OrderedDict = OrderedDict()
        self.cache_lock = threading.Lock()
        self.translator_lock = threading.Lock()
        self.translator_client = None
        self.translator_client_key = None
        self.ocr_engine = None
        self.ocr_lock = threading.Lock()
        self._overlay_suppressed_for_capture = False
        self.needs_region_reselection = self.config.coordinate_system != "physical-v1"
        self.current_api_key = ""
        self.worker_results: queue.Queue = queue.Queue()
        self.request_generation = 0
        self.refresh_after_busy = False
        self.stale_results_discarded = 0
        self.consecutive_failures = 0
        self.overlay = TranslationOverlay(root)
        self.hotkeys = GlobalHotkeys(
            root,
            lambda: self.toggle_running(from_hotkey=True),
            self.capture_now,
            self.toggle_overlay_drag,
            self.toggle_overlay_visibility,
            self.overlay.scroll_at,
            self._hotkey_registration_finished,
        )
        self._variables()
        self._style()
        self._build()
        self.api_base.trace_add("write", self._mark_connection_unknown)
        self.api_key.trace_add("write", self._mark_connection_unknown)
        self.network_mode.trace_add("write", self._mark_connection_unknown)
        self.proxy_url.trace_add("write", self._mark_connection_unknown)
        self.mode.trace_add("write", self._refresh_overlay)
        self.font_size.trace_add("write", self._refresh_overlay)
        self._apply_region_to_overlay()
        self.root.bind_all("<F8>", lambda _: self.toggle_running())
        self.root.bind_all("<F9>", lambda _: self.capture_now())
        self.root.bind_all("<F11>", lambda _: self.toggle_overlay_visibility())
        self.root.bind("<Map>", self._pause_if_control_panel_restored, add="+")
        self.hotkeys.start()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(250, self._scheduler)
        if self.config.local_ocr and not self.config.mock_mode:
            # RapidOCR has a noticeable one-time model initialization cost. Load it
            # while the user is choosing a region instead of charging that cost to
            # the first subtitle request.
            threading.Thread(
                target=self._warm_local_ocr,
                daemon=True,
                name="screenlingo-ocr-warmup",
            ).start()
        if startup_connection_warmup_allowed(
            self.current_api_key, self.config.mock_mode, self.config.network_mode
        ):
            # A /models request opens the reusable HTTPS connection and restores
            # the complete selector before the first dialogue needs translation.
            # It does not invoke a generation model or consume completion tokens.
            threading.Thread(
                target=self._warm_translator_connection,
                daemon=True,
                name="screenlingo-api-warmup",
            ).start()
        if self.needs_region_reselection:
            self._set_status("DPI 坐标已修复，请重新选择翻译区域", active=False)
        else:
            self._set_status("就绪 · 可开始实时翻译", active=None)

    def _warm_local_ocr(self) -> None:
        try:
            with self.ocr_lock:
                if self.ocr_engine is None:
                    self.ocr_engine = LocalOCREngine()
                    self.ocr_engine.warm_up()
        except Exception as exc:
            self.worker_results.put(("ocr_warmup_error", exc))

    def _warm_translator_connection(self) -> None:
        translator = None
        try:
            started = time.perf_counter()
            translator = self._get_translator(timeout=STARTUP_CONNECTION_TIMEOUT)
            models = translator.list_models()
            elapsed_ms = round((time.perf_counter() - started) * 1000)
            self.worker_results.put((
                "connection_warmup_success",
                (translator, models, elapsed_ms, translator.last_route),
            ))
        except Exception as exc:
            self.worker_results.put(("connection_warmup_error", (translator, exc)))

    def _variables(self) -> None:
        c = self.config
        saved_api_key = c.load_saved_api_key()
        self._saved_api_key_value = saved_api_key
        self.api_key = tk.StringVar(value=api_key_from_environment() or saved_api_key)
        self.current_api_key = self.api_key.get().strip()
        self.api_base = tk.StringVar(value=c.api_base)
        self.model = tk.StringVar(value=c.model)
        self.network_mode = tk.StringVar(value=c.network_mode)
        self.proxy_url = tk.StringVar(value=c.proxy_url)
        self.source_language = tk.StringVar(value=c.source_language)
        self.target_language = tk.StringVar(value=c.target_language)
        self.interval = tk.DoubleVar(value=c.interval_seconds)
        self.threshold = tk.DoubleVar(value=c.change_threshold)
        self.mode = tk.StringVar(value=c.overlay_mode)
        self.font_size = tk.IntVar(value=c.font_size)
        self.auto_minimize = tk.BooleanVar(value=c.auto_minimize)
        self.cost_saver = tk.BooleanVar(value=c.cost_saver)
        self.low_latency = tk.BooleanVar(value=c.low_latency)
        self.local_ocr = tk.BooleanVar(value=c.local_ocr)
        self.use_window_capture = tk.BooleanVar(value=c.use_window_capture)
        self.glossary = tk.StringVar(value=c.glossary)
        self.save_api_key = tk.BooleanVar(value=c.save_api_key and bool(saved_api_key))
        self.mock_mode = tk.BooleanVar(value=c.mock_mode)
        self.region_text = tk.StringVar()
        self.status = tk.StringVar(value="就绪 · 先选择游戏区域")
        self.api_connection = tk.StringVar(value="尚未检测连接")

    def _style(self) -> None:
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 24, "bold"), foreground="#102824")
        style.configure("Sub.TLabel", font=("Microsoft YaHei UI", 10), foreground="#49645f")
        style.configure("Section.TLabel", font=("Microsoft YaHei UI", 11, "bold"), foreground="#163f37")
        style.configure("Accent.TButton", font=("Microsoft YaHei UI", 11, "bold"), padding=(18, 10))
        style.configure("TButton", padding=(10, 7))

    def _build(self) -> None:
        outer = ttk.Frame(self.root, padding=22)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="ScreenLingo", style="Title.TLabel").pack(anchor="w")
        ttk.Label(outer, text="选择游戏画面，持续识别并显示自然、连贯的译文。", style="Sub.TLabel").pack(anchor="w", pady=(0, 18))

        api = ttk.LabelFrame(outer, text=" API 连接 ", padding=12)
        api.pack(fill="x")
        ttk.Label(api, text="API 地址", width=11).grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(api, textvariable=self.api_base).grid(row=0, column=1, columnspan=2, sticky="ew", pady=4)
        ttk.Label(api, text="模型", width=11).grid(row=1, column=0, sticky="w", pady=4)
        self.model_combo = ttk.Combobox(api, textvariable=self.model, state="normal")
        self.model_combo.grid(row=1, column=1, sticky="ew", pady=4)
        self.connect_button = ttk.Button(api, text="检测连接并读取模型", command=self.test_api_connection)
        self.connect_button.grid(row=1, column=2, sticky="e", padx=(8, 0), pady=4)
        ttk.Label(api, text="API Key", width=11).grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(api, textvariable=self.api_key, show="•").grid(row=2, column=1, sticky="ew", pady=4)
        ttk.Checkbutton(api, text="加密保存 Key", variable=self.save_api_key).grid(
            row=2, column=2, sticky="w", padx=(8, 0), pady=4
        )
        ttk.Label(api, text="网络路径", width=11).grid(row=3, column=0, sticky="w", pady=4)
        ttk.Combobox(api, textvariable=self.network_mode, values=NETWORK_MODES, state="readonly").grid(
            row=3, column=1, sticky="ew", pady=4
        )
        ttk.Entry(api, textvariable=self.proxy_url).grid(row=3, column=2, sticky="ew", padx=(8, 0), pady=4)
        ttk.Checkbutton(api, text="本地演示模式（不调用 API）", variable=self.mock_mode).grid(row=4, column=1, sticky="w", pady=(5, 0))
        ttk.Label(api, text="手动时填写代理地址", style="Sub.TLabel").grid(row=4, column=2, sticky="w", padx=(8, 0))
        self.connection_label = ttk.Label(
            api, textvariable=self.api_connection, style="Sub.TLabel", wraplength=520, justify="left"
        )
        self.connection_label.grid(row=5, column=1, columnspan=2, sticky="w", pady=(6, 0))
        api.columnconfigure(1, weight=1)

        translate = ttk.LabelFrame(outer, text=" 翻译设置 ", padding=12)
        translate.pack(fill="x", pady=(12, 0))
        ttk.Label(translate, text="源语言").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=5)
        ttk.Combobox(translate, textvariable=self.source_language, values=("自动检测",) + LANGUAGES, state="readonly", width=20).grid(row=0, column=1, sticky="ew", pady=5)
        ttk.Label(translate, text="目标语言").grid(row=0, column=2, sticky="w", padx=(18, 10), pady=5)
        ttk.Combobox(translate, textvariable=self.target_language, values=LANGUAGES, state="readonly", width=18).grid(row=0, column=3, sticky="ew", pady=5)
        ttk.Label(translate, text="显示方式").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=5)
        ttk.Combobox(translate, textvariable=self.mode, values=("原位覆盖", "底部字幕"), state="readonly", width=20).grid(row=1, column=1, sticky="ew", pady=5)
        ttk.Label(translate, text="字号").grid(row=1, column=2, sticky="w", padx=(18, 10), pady=5)
        ttk.Spinbox(translate, from_=12, to=48, textvariable=self.font_size, width=8).grid(row=1, column=3, sticky="w", pady=5)
        ttk.Label(translate, text="人物/术语表").grid(row=2, column=0, sticky="w", padx=(0, 10), pady=5)
        ttk.Entry(translate, textvariable=self.glossary).grid(
            row=2, column=1, columnspan=3, sticky="ew", pady=5
        )
        ttk.Label(
            translate,
            text="可选：原名=固定译名；人物性别/称呼也可写入，用分号分隔",
            style="Sub.TLabel",
        ).grid(row=3, column=1, columnspan=3, sticky="w")
        translate.columnconfigure(1, weight=1)
        translate.columnconfigure(3, weight=1)

        capture = ttk.LabelFrame(outer, text=" 捕获区域与频率 ", padding=12)
        capture.pack(fill="x", pady=(12, 0))
        ttk.Label(capture, textvariable=self.region_text).grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Button(capture, text="绑定前台游戏", command=self.bind_game_window).grid(
            row=0, column=2, sticky="e", padx=(8, 0)
        )
        ttk.Button(capture, text="手动选择区域", command=self.select_region).grid(
            row=0, column=3, sticky="e", padx=(8, 0)
        )
        ttk.Label(
            capture,
            text="推荐直接使用默认实时参数；识别异常时再展开调整",
            style="Sub.TLabel",
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(10, 0))
        self.capture_advanced_button = ttk.Button(
            capture, text="显示高级捕获设置", command=self.toggle_capture_advanced
        )
        self.capture_advanced_button.grid(row=1, column=3, sticky="e", pady=(8, 0))

        self.capture_advanced_frame = ttk.Frame(capture)
        self.capture_advanced_frame.grid(
            row=2, column=0, columnspan=4, sticky="ew", pady=(8, 0)
        )
        ttk.Label(self.capture_advanced_frame, text="请求间隔（秒）").grid(
            row=0, column=0, sticky="w", pady=(4, 0)
        )
        ttk.Spinbox(
            self.capture_advanced_frame, from_=0.25, to=10.0, increment=0.25,
            textvariable=self.interval, width=9,
        ).grid(row=0, column=1, sticky="w", pady=(4, 0))
        ttk.Label(self.capture_advanced_frame, text="更新阈值").grid(
            row=0, column=2, sticky="e", padx=(20, 8), pady=(4, 0)
        )
        ttk.Spinbox(
            self.capture_advanced_frame, from_=0.0, to=30.0, increment=0.5,
            textvariable=self.threshold, width=9,
        ).grid(row=0, column=3, sticky="e", pady=(4, 0))
        ttk.Checkbutton(
            self.capture_advanced_frame, text="开始后最小化控制面板", variable=self.auto_minimize
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Checkbutton(
            self.capture_advanced_frame, text="省流模式（缓存、降低图片尺寸并限制输出）", variable=self.cost_saver
        ).grid(row=1, column=2, columnspan=2, sticky="e", pady=(8, 0))
        ttk.Checkbutton(
            self.capture_advanced_frame, text="实时优先（限制段数与输出，保留高清识别）", variable=self.low_latency
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Checkbutton(
            self.capture_advanced_frame, text="本地 OCR + 文本翻译（推荐，更快）", variable=self.local_ocr
        ).grid(row=2, column=2, columnspan=2, sticky="e", pady=(8, 0))
        self.capture_advanced_frame.columnconfigure(1, weight=1)
        self.capture_advanced_frame.grid_remove()
        capture.columnconfigure(1, weight=1)

        actions = ttk.Frame(outer)
        actions.pack(fill="x", pady=(18, 0))
        self.start_button = ttk.Button(actions, text=f"开始实时翻译  {TOGGLE_HOTKEY}", style="Accent.TButton", command=self.toggle_running)
        self.start_button.pack(side="left", fill="x", expand=True)
        ttk.Button(actions, text=f"翻译当前画面  {CAPTURE_HOTKEY}", command=self.capture_now).pack(side="left", padx=(10, 0))
        self.visibility_button = ttk.Button(
            actions, text=f"隐藏译文  {OVERLAY_HOTKEY}", command=self.toggle_overlay_visibility
        )
        self.visibility_button.pack(side="left", padx=(10, 0))

        status_bar = ttk.Frame(outer)
        status_bar.pack(fill="x", pady=(16, 0))
        self.status_dot = tk.Canvas(status_bar, width=12, height=12, highlightthickness=0)
        self.status_dot.create_oval(2, 2, 10, 10, fill="#7c8b88", outline="")
        self.status_dot.pack(side="left")
        ttk.Label(status_bar, textvariable=self.status, style="Sub.TLabel").pack(side="left", padx=(6, 0))
        status_actions = ttk.Frame(status_bar)
        status_actions.pack(side="right")
        self.drag_button = ttk.Button(status_actions, text=f"移动译文  {MOVE_HOTKEY}", command=self.toggle_overlay_drag)
        self.drag_button.pack(side="left", padx=(0, 8))
        ttk.Button(status_actions, text="清除译文与缓存", command=self.clear_translation_state).pack(side="left")

    def _entry_row(self, parent, label: str, variable: tk.StringVar, row: int, show: str | None = None) -> None:
        ttk.Label(parent, text=label, width=11).grid(row=row, column=0, sticky="w", pady=4)
        ttk.Entry(parent, textvariable=variable, show=show or "").grid(row=row, column=1, sticky="ew", pady=4)
        parent.columnconfigure(1, weight=1)

    def _set_status(self, text: str, active: bool | None = None) -> None:
        compact = " ".join(str(text).split())
        self.status.set(compact if len(compact) <= 110 else compact[:107] + "...")
        color = "#16a37a" if active else ("#e04b45" if active is False else "#7c8b88")
        self.status_dot.itemconfigure(1, fill=color)

    def _hotkey_registration_finished(self, failures: tuple[tuple[str, int], ...]) -> None:
        if not failures:
            return
        labels = "、".join(label for label, _error in failures)
        self._set_status(f"全局快捷键注册失败：{labels}；界面按钮仍可正常使用", active=False)

    def _mark_connection_unknown(self, *_args) -> None:
        if not self.connection_busy:
            self.api_connection.set("地址或密钥已更改，请重新检测")

    def _refresh_overlay(self, *_args) -> None:
        if self.last_result is None or not self.overlay_visible:
            return
        try:
            mode = self.mode.get()
            font_size = max(12, min(48, int(self.font_size.get())))
        except (ValueError, tk.TclError):
            return
        self.overlay.show_result(self.last_result, mode, font_size)

    def clear_translation_state(self) -> None:
        self.request_generation += 1
        self.refresh_after_busy = False
        self.stale_results_discarded = 0
        self.consecutive_failures = 0
        self.overlay.hide()
        self.last_result = None
        self.last_signature = None
        self.last_result_empty = False
        self.has_translation = False
        self.last_ocr_source = ""
        self.last_success_status = ""
        self.ocr_focus_box = None
        with self.cache_lock:
            self.translation_cache.clear()
        with self.translator_lock:
            if self.translator_client is not None:
                self.translator_client.reset_context()
        self._set_status("译文与本次会话缓存已清除")

    def toggle_overlay_drag(self) -> None:
        enabled = self.overlay.toggle_drag_mode()
        self.drag_button.configure(text=f"结束移动  {MOVE_HOTKEY}" if enabled else f"移动译文  {MOVE_HOTKEY}")
        self._set_status(
            "移动模式：拖动译文框；字幕滚轮始终可用" if enabled else "已固定译文框位置；字幕滚轮始终可用",
            active=None,
        )

    def toggle_overlay_visibility(self) -> None:
        self.overlay_visible = not self.overlay_visible
        if self.overlay_visible:
            self.visibility_button.configure(text=f"隐藏译文  {OVERLAY_HOTKEY}")
            if self.last_result is not None and self.has_translation:
                self.overlay.show_result(
                    self.last_result, self.config.overlay_mode, self.config.font_size
                )
            self._set_status("译文已显示；实时识别状态未改变", active=True if self.running else None)
        else:
            self.visibility_button.configure(text=f"显示译文  {OVERLAY_HOTKEY}")
            self.overlay.hide()
            self._set_status("译文已隐藏；实时识别仍在后台继续", active=True if self.running else None)

    def toggle_capture_advanced(self) -> None:
        self.capture_advanced_visible = not self.capture_advanced_visible
        if self.capture_advanced_visible:
            self.capture_advanced_frame.grid()
            self.capture_advanced_button.configure(text="收起高级捕获设置")
            self.root.minsize(700, 890)
        else:
            self.capture_advanced_frame.grid_remove()
            self.capture_advanced_button.configure(text="显示高级捕获设置")
            self.root.minsize(700, 820)

    def test_api_connection(self) -> None:
        if self.connection_busy:
            return
        try:
            self._sync_config()
        except (OSError, ValueError, tk.TclError) as exc:
            self.api_connection.set(f"设置错误：{exc}")
            return
        if self.config.mock_mode:
            self.api_connection.set("本地演示模式已启用，不会连接 API")
            return
        if not self.config.api_base:
            self.api_connection.set("请填写 API 地址")
            return
        if not self.current_api_key:
            self.api_connection.set("请填写 API Key")
            return

        self.connection_busy = True
        self.connect_button.configure(state="disabled", text="正在连接…")
        self.api_connection.set(f"正在访问 {VisionTranslator(self.config.api_base, '', '').models_endpoint}")
        worker = threading.Thread(target=self._connection_worker, daemon=True, name="screenlingo-connection")
        worker.start()

    def _connection_worker(self) -> None:
        started = time.perf_counter()
        try:
            translator = self._get_translator(timeout=20.0)
            models = translator.list_models()
            elapsed_ms = round((time.perf_counter() - started) * 1000)
            self.worker_results.put(("connection_success", (models, elapsed_ms, translator.last_route)))
        except Exception as exc:
            self.worker_results.put(("connection_error", exc))

    def _get_translator(self, timeout: float = 45.0) -> VisionTranslator:
        c = self.config
        key = (
            c.api_base, self.current_api_key, c.model, c.network_mode,
            c.proxy_url, c.cost_saver, c.low_latency, c.overlay_mode,
            c.glossary,
        )
        with self.translator_lock:
            if self.translator_client is None or self.translator_client_key != key:
                self.translator_client = VisionTranslator(
                    c.api_base,
                    self.current_api_key,
                    c.model,
                    timeout=timeout,
                    network_mode=c.network_mode,
                    proxy_url=c.proxy_url,
                    cost_saver=c.cost_saver,
                    low_latency=c.low_latency,
                    persistent=True,
                    subtitle_mode=c.overlay_mode == "底部字幕",
                    glossary=c.glossary,
                )
                self.translator_client_key = key
            else:
                self.translator_client.timeout = timeout
            return self.translator_client

    def select_region(self) -> None:
        self.use_window_capture.set(False)
        self.config.use_window_capture = False
        self.config.bound_window_title = ""
        self.config.bound_process_name = ""
        self.bound_window_handle = 0
        self.overlay.hide()
        self.root.iconify()
        self.root.after(250, lambda: RegionSelector(self.root, self._region_selected))

    def bind_game_window(self) -> None:
        """Minimize briefly, then bind whichever game becomes the foreground window."""
        self.overlay.hide()
        self.root.iconify()
        self._set_status("请切到游戏；1 秒后自动绑定整个游戏客户区…", active=True)
        self.root.after(1000, self._finish_game_window_binding)

    def _finish_game_window_binding(self) -> None:
        region = foreground_window_region()
        self.root.deiconify()
        self.root.lift()
        if region is None:
            self._set_status("未找到可绑定的前台游戏窗口，请重试", active=False)
            return
        if region.hwnd == self.root.winfo_id() or region.title.startswith("ScreenLingo"):
            self._set_status("绑定失败：前台仍是 ScreenLingo，请点击后立即切回游戏", active=False)
            return
        self.bound_window_handle = region.hwnd
        self.use_window_capture.set(True)
        self.config.use_window_capture = True
        self.config.bound_window_title = region.title
        self.config.bound_process_name = region.process_name
        self.config.region_x, self.config.region_y = region.x, region.y
        self.config.region_width, self.config.region_height = region.width, region.height
        self.config.coordinate_system = "physical-v1"
        self.config.save()
        self.clear_translation_state()
        self._apply_region_to_overlay()
        self._set_status(f"已绑定游戏窗口：{region.title}", active=True)

    def _refresh_bound_window_region(self) -> bool:
        if not self.config.use_window_capture:
            return True
        region = find_window_region(
            self.config.bound_window_title,
            self.bound_window_handle,
            self.config.bound_process_name,
        )
        if region is None:
            return False
        self.bound_window_handle = region.hwnd
        self.config.bound_window_title = region.title
        self.config.bound_process_name = region.process_name
        geometry = (region.x, region.y, region.width, region.height)
        current = (
            self.config.region_x, self.config.region_y,
            self.config.region_width, self.config.region_height,
        )
        if geometry != current:
            (
                self.config.region_x, self.config.region_y,
                self.config.region_width, self.config.region_height,
            ) = geometry
            self._apply_region_to_overlay()
        return True

    def _restore_bound_game_focus(self) -> bool:
        if not self.config.use_window_capture:
            return False
        if not self._refresh_bound_window_region():
            return False
        return restore_foreground_window(self.bound_window_handle)

    def _region_selected(self, x: int, y: int, width: int, height: int) -> None:
        self.root.deiconify()
        self.needs_region_reselection = False
        self.config.region_x, self.config.region_y = x, y
        self.config.region_width, self.config.region_height = width, height
        self.config.coordinate_system = "physical-v1"
        self.config.save()
        self.clear_translation_state()
        self._apply_region_to_overlay()
        self._set_status("区域已更新，可以开始翻译")

    def _apply_region_to_overlay(self) -> None:
        c = self.config
        large_note = (
            " · 选区过大，只框对白区会明显更快"
            if not c.use_window_capture and c.region_width * c.region_height > 1_200_000
            else ""
        )
        bound_title = c.bound_window_title
        if len(bound_title) > 27:
            bound_title = bound_title[:26] + "…"
        binding_note = (
            f" · 已绑定：{bound_title}"
            if c.use_window_capture and c.bound_window_title else ""
        )
        self.region_text.set(
            f"区域：{c.region_width} × {c.region_height}，位置 ({c.region_x}, {c.region_y})"
            f"{binding_note}{large_note}"
        )
        self.overlay.set_region(c.region_x, c.region_y, c.region_width, c.region_height)

    def _sync_config(self, persist: bool = True) -> None:
        c = self.config
        c.api_base = self.api_base.get().strip()
        selected_model = self.model.get().strip()
        c.model = effective_visual_model(c.api_base, selected_model)
        if not c.model:
            raise ValueError("请选择或输入模型")
        c.network_mode = self.network_mode.get()
        c.proxy_url = self.proxy_url.get().strip()
        c.source_language = self.source_language.get()
        c.target_language = self.target_language.get()
        c.auto_minimize = bool(self.auto_minimize.get())
        c.cost_saver = bool(self.cost_saver.get())
        c.low_latency = bool(self.low_latency.get())
        c.local_ocr = bool(self.local_ocr.get())
        c.use_window_capture = bool(self.use_window_capture.get())
        c.glossary = self.glossary.get().strip()[:4000]
        c.interval_seconds = effective_interval(float(self.interval.get()), c.cost_saver, c.low_latency)
        if abs(float(self.interval.get()) - c.interval_seconds) > 0.001:
            self.interval.set(c.interval_seconds)
        c.change_threshold = max(0.0, float(self.threshold.get()))
        c.overlay_mode = self.mode.get()
        c.font_size = max(12, min(48, int(self.font_size.get())))
        c.mock_mode = bool(self.mock_mode.get())
        self.current_api_key = self.api_key.get().strip()
        c.save_api_key = bool(self.save_api_key.get())
        if c.save_api_key and self.current_api_key:
            if self.current_api_key != self._saved_api_key_value or not c.api_key_encrypted:
                c.api_key_encrypted = protect_api_key(self.current_api_key)
                self._saved_api_key_value = self.current_api_key
        else:
            c.api_key_encrypted = ""
            self._saved_api_key_value = ""
        if persist:
            c.save()

    def toggle_running(self, from_hotkey: bool = False) -> None:
        if not self.running:
            if self.needs_region_reselection:
                messagebox.showerror("需要重新选择区域", "DPI 坐标系统已经修复，请先重新选择翻译区域。")
                return
            try:
                self._sync_config()
            except (OSError, ValueError, tk.TclError) as exc:
                messagebox.showerror("设置错误", str(exc))
                return
            if not self.config.mock_mode and not self.api_key.get().strip():
                messagebox.showerror("缺少 API Key", "请填写 API Key，或勾选本地演示模式。")
                return
        self.running = not self.running
        self.start_button.configure(
            text=(f"停止实时翻译  {TOGGLE_HOTKEY}" if self.running else f"开始实时翻译  {TOGGLE_HOTKEY}")
        )
        self._set_status(
            "实时翻译运行中" if self.running else "实时翻译已暂停",
            active=True if self.running else None,
        )
        if self.running:
            self.consecutive_failures = 0
            force = force_on_realtime_start(self.has_translation, self.last_signature)
            if not force:
                self.last_request_at = time.monotonic()
            if self.config.auto_minimize:
                self.root.iconify()
                self._restore_bound_game_focus()
                if force:
                    self.root.after(
                        AUTO_MINIMIZE_SETTLE_MS,
                        lambda: self.capture_once(force=True),
                    )
            else:
                if force:
                    self.capture_once(force=True)
        else:
            self.request_generation += 1
            self.refresh_after_busy = False
            if not from_hotkey:
                self.root.deiconify()
                self.root.lift()

    def capture_now(self) -> None:
        if self.busy:
            self.request_generation += 1
            self.refresh_after_busy = True
            self._set_status("已收到新的画面翻译请求 · 当前请求结束后立即更新", active=True)
            return
        try:
            should_minimize = bool(self.auto_minimize.get())
        except tk.TclError:
            should_minimize = False
        if should_minimize and self.root.state() not in ("iconic", "withdrawn"):
            self.root.iconify()
            self._restore_bound_game_focus()
            self.root.after(
                AUTO_MINIMIZE_SETTLE_MS,
                lambda: self.capture_once(force=True),
            )
        else:
            self.capture_once(force=True)

    def _scheduler(self) -> None:
        self._drain_worker_results()
        decision = capture_decision(
            self.running,
            self.busy,
            self.last_result_empty,
            time.monotonic() - self.last_request_at,
            self.config.interval_seconds,
        )
        if decision is not None:
            self.capture_once(force=decision)
        self.root.after(200, self._scheduler)

    def _pause_if_control_panel_restored(self, event) -> None:
        if event.widget is not self.root or not self.running:
            return
        self.running = False
        self.request_generation += 1
        self.refresh_after_busy = False
        self.start_button.configure(text=f"开始实时翻译  {TOGGLE_HOTKEY}")
        self._set_status(
            "控制面板已恢复，实时翻译自动暂停，避免面板遮挡游戏捕获",
            active=None,
        )

    def _drain_worker_results(self) -> None:
        while True:
            try:
                kind, payload = self.worker_results.get_nowait()
            except queue.Empty:
                return
            if kind == "success":
                request_id, result, difference, cache_hit, elapsed_ms = payload
                if request_id != self.request_generation:
                    self._finish_obsolete_request()
                    continue
                self._finish_success(result, difference, cache_hit, elapsed_ms)
            elif kind == "translating":
                if payload == self.request_generation:
                    self._set_status("正在请求 API 翻译…", active=True)
            elif kind == "ocr":
                if payload == self.request_generation:
                    self._set_status("正在本地识别画面文字…", active=True)
            elif kind == "skipped":
                request_id, difference = payload
                if request_id != self.request_generation:
                    self._finish_obsolete_request()
                    continue
                self._finish_skipped(difference)
            elif kind == "stale":
                request_id, result, difference, stale_retry, elapsed_ms = payload
                if request_id != self.request_generation:
                    self._finish_obsolete_request()
                    continue
                self._finish_stale(
                    result, difference, stale_retry, elapsed_ms
                )
            elif kind == "connection_success":
                self._finish_connection_success(*payload)
            elif kind == "connection_error":
                self._finish_connection_error(payload)
            elif kind == "connection_warmup_success":
                self._finish_connection_warmup(*payload)
            elif kind == "connection_warmup_error":
                self._finish_connection_warmup_error(*payload)
            elif kind == "ocr_warmup_error":
                if self.config.local_ocr:
                    self._set_status(
                        f"本地 OCR 初始化失败：{payload} · 可重新安装依赖或关闭本地 OCR",
                        active=False,
                    )
            else:
                request_id, error = payload
                if request_id != self.request_generation:
                    self._finish_obsolete_request()
                    continue
                self._finish_error(error)

    def _finish_obsolete_request(self) -> None:
        self.busy = False
        self._restore_overlay_after_capture()
        if self.refresh_after_busy:
            self.stale_results_discarded += 1
            self.refresh_after_busy = False
            self.root.after(0, lambda: self.capture_once(force=True))

    def _finish_connection_success(self, models: tuple[str, ...], elapsed_ms: int, route: str) -> None:
        self.connection_busy = False
        self.connect_button.configure(state="normal", text="重新检测并刷新模型")
        self.model_combo.configure(values=models)
        current = self.model.get().strip()
        if not current:
            self.model.set(models[0])
        self.api_connection.set(
            f"连接成功 · 已完整读取 {len(models)} 个可调用模型 · {elapsed_ms} ms · 网络：{route} · "
            "/models 不保证模型支持图片"
        )
        self._set_status(f"API 连接成功，当前模型：{self.model.get()}", active=True)
        self._sync_config()

    def _finish_connection_error(self, error: Exception) -> None:
        self.connection_busy = False
        self.connect_button.configure(state="normal", text="重新检测连接")
        self.api_connection.set(str(error))
        self._set_status("API 连接检测失败", active=False)

    def _finish_connection_warmup(
        self,
        translator: VisionTranslator,
        models: tuple[str, ...],
        elapsed_ms: int,
        route: str,
    ) -> None:
        with self.translator_lock:
            if translator is not self.translator_client or self.connection_busy:
                return
        self.model_combo.configure(values=models)
        self.api_connection.set(
            f"后台连接已预热 · 已完整读取 {len(models)} 个模型 · {elapsed_ms} ms · 网络：{route}"
        )

    def _finish_connection_warmup_error(
        self, translator: VisionTranslator | None, error: Exception
    ) -> None:
        with self.translator_lock:
            if translator is not self.translator_client or self.connection_busy:
                return
        detail = " ".join(str(error).split())
        if len(detail) > 120:
            detail = detail[:117] + "..."
        self.api_connection.set(f"后台预连接未完成，首次翻译时会重试：{detail}")

    def capture_once(self, force: bool = False, stale_retry: bool = True) -> None:
        if self.busy:
            if force:
                self.request_generation += 1
                self.refresh_after_busy = True
            return
        if self.needs_region_reselection:
            self._set_status("请先重新选择翻译区域", active=False)
            return
        try:
            self._sync_config(persist=False)
        except (OSError, ValueError, tk.TclError) as exc:
            self._set_status(f"设置错误：{exc}", active=False)
            return
        if not self._refresh_bound_window_region():
            self.last_request_at = time.monotonic()
            self._set_status(
                f"等待已绑定的游戏窗口恢复：{self.config.bound_window_title}",
                active=None,
            )
            return
        self.busy = True
        self.request_generation += 1
        request_id = self.request_generation
        self.last_request_at = time.monotonic()
        c = self.config
        self._overlay_suppressed_for_capture = self.overlay.intersects_region(
            c.region_x, c.region_y, c.region_width, c.region_height
        )
        if self._overlay_suppressed_for_capture:
            self.overlay.window.withdraw()
            self.root.update_idletasks()
        if force or self.last_signature is None:
            self._set_status("正在读取画面…", active=True)
        thread = threading.Thread(
            target=self._translate_worker,
            args=(force, request_id, stale_retry),
            daemon=True,
            name="screenlingo-translate",
        )
        thread.start()

    def _translate_worker(self, force: bool, request_id: int, stale_retry: bool) -> None:
        try:
            c = self.config
            request_started = time.perf_counter()
            dimension = effective_image_dimension(
                c.max_image_dimension, c.cost_saver, c.low_latency
            )
            if c.use_window_capture and c.low_latency:
                # Full game windows contain far more background than a dialogue
                # strip. Start smaller for responsive OCR, then retry at 960 only
                # when the fast pass finds no usable text.
                dimension = min(dimension, 720)

            def capture_current_region(requested_dimension=dimension):
                return capture_region(
                    c.region_x, c.region_y, c.region_width, c.region_height,
                    requested_dimension,
                )

            previous_signature = self.last_signature
            frame = capture_current_region()
            difference = frame_difference(previous_signature, frame.signature)
            if (
                not force and c.local_ocr and not c.mock_mode
                and difference >= c.change_threshold
            ):
                frame, _settle_ms = wait_for_stable_frame(
                    capture_current_region, frame, c.change_threshold
                )
                difference = frame_difference(previous_signature, frame.signature)
            self.last_signature = signature_after_change_check(
                previous_signature, frame.signature,
                force, difference, c.change_threshold,
            )
            if not force and difference < c.change_threshold:
                self.worker_results.put(("skipped", (request_id, difference)))
                return
            cache_key = (
                c.model, c.source_language, c.target_language,
                c.cost_saver, c.low_latency, c.local_ocr, c.glossary, frame.signature,
            )
            use_cache = c.cost_saver or c.low_latency
            if use_cache and frame_cache_allowed(c.local_ocr, c.mock_mode):
                with self.cache_lock:
                    cached_result = lru_get(self.translation_cache, cache_key)
                if cached_result is not None:
                    self.worker_results.put(("success", (request_id, cached_result, difference, True, 0)))
                    return
            translator = (
                MockTranslator()
                if c.mock_mode
                else self._get_translator(timeout=effective_request_timeout(c.low_latency))
            )
            if c.local_ocr and not c.mock_mode:
                self.worker_results.put(("ocr", request_id))
                with self.ocr_lock:
                    if self.ocr_engine is None:
                        self.ocr_engine = LocalOCREngine()
                    focus_box = ocr_focus_for_request(
                        self.ocr_focus_box, frame.width, frame.height,
                        c.use_window_capture, c.low_latency, force,
                    )
                    ocr_lines, ocr_ms = self.ocr_engine.recognize(
                        frame.png, limit=4 if c.low_latency else 8,
                        focus_box=focus_box,
                    )
                    ocr_mode = "自适应文本带" if focus_box is not None else "全窗口"
                    if focus_box is not None and focused_ocr_needs_full_scan(
                        ocr_lines, self.last_ocr_source, difference, c.change_threshold
                    ):
                        full_lines, full_ocr_ms = self.ocr_engine.recognize(
                            frame.png, limit=4 if c.low_latency else 8
                        )
                        ocr_ms += full_ocr_ms
                        ocr_mode = "文本带→全窗口回退"
                        if full_lines:
                            ocr_lines = full_lines
                    if not ocr_lines and c.use_window_capture and dimension < 960:
                        fallback_frame = capture_current_region(
                            min(c.max_image_dimension, 960)
                        )
                        ocr_lines, fallback_ocr_ms = self.ocr_engine.recognize(
                            fallback_frame.png, limit=4 if c.low_latency else 8
                        )
                        ocr_ms += fallback_ocr_ms
                        frame = fallback_frame
                        ocr_mode = "高清全窗口回退"
                    if ocr_lines:
                        self.ocr_focus_box = normalized_focus_box(
                            ocr_lines, frame.width, frame.height
                        )
                    elif focus_box is None or "回退" in ocr_mode:
                        self.ocr_focus_box = None
                if c.overlay_mode == "底部字幕":
                    # A visual-novel sentence is often split into several OCR boxes.
                    # Bottom subtitles do not need box-level placement, so translate
                    # the complete active utterance as one item.  This prevents the
                    # model from dropping one of several tiny JSON entries and also
                    # reduces response overhead on the realtime path.
                    utterance = " ".join(line.text.strip() for line in ocr_lines if line.text.strip())
                    source_segments = (
                        (Segment(utterance, "", 0, 0, 1000, 100),)
                        if utterance else ()
                    )
                else:
                    source_segments = tuple(
                        Segment(
                            line.text,
                            "",
                            round(line.x * 1000 / frame.width),
                            round(line.y * 1000 / frame.height),
                            max(1, round(line.width * 1000 / frame.width)),
                            max(1, round(line.height * 1000 / frame.height)),
                        )
                        for line in ocr_lines
                    )
                if source_segments:
                    source_text = "\n".join(segment.source for segment in source_segments)
                    text_cache_key = (
                        "ocr-text", c.model, c.source_language, c.target_language,
                        c.cost_saver, c.low_latency, c.glossary,
                        normalize_ocr_text(source_text),
                    )
                    if use_cache:
                        with self.cache_lock:
                            cached_result = lru_get(self.translation_cache, text_cache_key)
                        if cached_result is not None:
                            elapsed_ms = round((time.perf_counter() - request_started) * 1000)
                            self.worker_results.put(
                                ("success", (request_id, cached_result, difference, True, elapsed_ms))
                            )
                            return
                    if (
                        self.has_translation and self.last_result is not None
                        and ocr_text_is_jitter(self.last_ocr_source, source_text)
                    ):
                        elapsed_ms = round((time.perf_counter() - request_started) * 1000)
                        self.worker_results.put(
                            ("success", (request_id, self.last_result, difference, True, elapsed_ms))
                        )
                        return
                    self.worker_results.put(("translating", request_id))
                    result = translator.translate_text(
                        source_segments, c.source_language, c.target_language
                    )
                    result = replace(result, ocr_ms=ocr_ms, ocr_mode=ocr_mode)
                    if use_cache:
                        with self.cache_lock:
                            lru_put(self.translation_cache, text_cache_key, result)
                else:
                    result = TranslationResult(
                        (), c.source_language, "local_ocr",
                        backend="本地 OCR + 文本翻译", ocr_ms=ocr_ms,
                        ocr_mode=ocr_mode,
                    )
            else:
                self.worker_results.put(("translating", request_id))
                result = translator.translate(frame.png, c.source_language, c.target_language)
            elapsed_ms = round((time.perf_counter() - request_started) * 1000)
            if (
                use_cache and result.segments
                and frame_cache_allowed(c.local_ocr, c.mock_mode)
            ):
                with self.cache_lock:
                    lru_put(self.translation_cache, cache_key, result)
            current_frame = capture_current_region()
            stale_difference = frame_difference(frame.signature, current_frame.signature)
            self.last_signature = current_frame.signature
            if request_result_is_stale(frame.signature, current_frame.signature, c.change_threshold):
                self.worker_results.put(
                    (
                        "stale",
                        (
                            request_id, result, stale_difference,
                            stale_retry, elapsed_ms,
                        ),
                    )
                )
                return
            self.worker_results.put(("success", (request_id, result, difference, False, elapsed_ms)))
        except Exception as exc:
            self.worker_results.put(("translation_error", (request_id, exc)))

    def _restore_overlay_after_capture(self) -> None:
        if not self._overlay_suppressed_for_capture:
            return
        self._overlay_suppressed_for_capture = False
        if self.overlay_visible and self.last_result is not None and self.has_translation:
            self.overlay.show_result(
                self.last_result, self.config.overlay_mode, self.config.font_size
            )

    def _finish_success(
        self, result, difference: float, cache_hit: bool = False, elapsed_ms: int = 0
    ) -> None:
        self.busy = False
        self.refresh_after_busy = False
        self.consecutive_failures = 0
        if retain_previous_translation_on_empty(
            self.running, self.has_translation, result
        ):
            self.last_result_empty = True
            self._restore_overlay_after_capture()
            self._set_status(
                "当前为转场或暂未识别到正文 · 保留上一条译文并继续等待",
                active=True,
            )
            return
        self.last_result = result
        self.last_result_empty = not bool(result.segments)
        self.has_translation = bool(result.segments)
        if getattr(result, "backend", "") == "本地 OCR + 文本翻译" and result.segments:
            self.last_ocr_source = "\n".join(segment.source for segment in result.segments)
        if self.overlay_visible:
            self.overlay.show_result(result, self.config.overlay_mode, self.config.font_size)
        else:
            self.overlay.hide()
        if not result.segments:
            self._set_status(f"当前区域未识别到可翻译文字 · 等待画面变化或按 {CAPTURE_HOTKEY} 重试", active=None)
            return
        if not cache_hit and not self.config.mock_mode:
            self.api_connection.set(f"翻译 API 可用 · 当前模型：{self.model.get()}")
        language = f" · 检测到 {result.detected_language}" if result.detected_language else ""
        cost_note = " · 命中缓存，未调用 API" if cache_hit else ""
        latency_note = "" if cache_hit else f" · 总耗时 {elapsed_ms} ms"
        if not cache_hit and getattr(result, "backend", "") == "本地 OCR + 文本翻译":
            latency_note += (
                f"（OCR {getattr(result, 'ocr_ms', 0)} ms + "
                f"文本翻译 {getattr(result, 'translation_ms', 0)} ms）"
            )
            if getattr(result, "ocr_mode", ""):
                latency_note += f" · {result.ocr_mode}"
        stale_note = (
            f" · 已跳过 {self.stale_results_discarded} 条过期结果"
            if self.stale_results_discarded else ""
        )
        self.stale_results_discarded = 0
        quality_note = ""
        if getattr(result, "quality_repaired", False):
            quality_note = " · 翻译 Skill 已自动纠偏"
        self.last_success_status = (
            f"已覆盖 {len(result.segments)} 段译文{language}{latency_note}{quality_note} · "
            f"画面变化 {difference:.1f}{cost_note}{stale_note}"
        )
        self._set_status(self.last_success_status, active=True)

    def _finish_skipped(self, difference: float) -> None:
        self.busy = False
        self.refresh_after_busy = False
        self._restore_overlay_after_capture()
        if self.has_translation:
            # Keep the last useful latency/cache/quality result visible. Updating
            # this label every 0.5 s with "unchanged" hides the only actionable
            # performance information from a realtime user.
            if not self.last_success_status:
                self._set_status("当前译文保持显示，等待新台词", active=True)
        else:
            self._set_status(f"画面未变化 · 按 {CAPTURE_HOTKEY} 可强制重新识别 · 变化 {difference:.1f}")

    def _finish_stale(
        self, result, difference: float, stale_retry: bool, elapsed_ms: int
    ) -> None:
        self.busy = False
        self.refresh_after_busy = False
        self.stale_results_discarded += 1
        if stale_text_result_can_be_shown(
            result, elapsed_ms,
            self.config.local_ocr, self.config.low_latency,
        ):
            self.last_result = result
            self.last_result_empty = False
            self.has_translation = True
            if getattr(result, "backend", "") == "本地 OCR + 文本翻译":
                self.last_ocr_source = "\n".join(
                    segment.source for segment in result.segments
                )
            if self.overlay_visible:
                self.overlay.show_result(
                    result, self.config.overlay_mode, self.config.font_size
                )
            else:
                self.overlay.hide()
            self._overlay_suppressed_for_capture = False
            self._set_status(
                f"画面已更新，先显示上一条译文并立即追赶 · "
                f"总耗时 {elapsed_ms} ms · 变化 {difference:.1f}",
                active=True,
            )
        else:
            self._restore_overlay_after_capture()
            retained = " · 已保留上一条译文" if self.has_translation else ""
            if not self.has_translation:
                self.overlay.hide()
            self._set_status(
                f"画面在翻译期间已更新，已跳过过期结果{retained} · "
                f"变化 {difference:.1f}",
                active=True,
            )
        if self.running:
            self.last_request_at = 0.0
        elif stale_retry:
            self.root.after(0, lambda: self.capture_once(force=True, stale_retry=False))

    def _retry_failed_request(self) -> None:
        if self.running and not self.busy:
            self.capture_once(force=True)

    def _finish_error(self, error: Exception) -> None:
        self.busy = False
        self.refresh_after_busy = False
        self.last_result_empty = False
        self.consecutive_failures += 1
        if hasattr(self, "config") and not self.config.mock_mode:
            self.api_connection.set(f"翻译请求失败：{error}")
        if self.running and self.consecutive_failures <= MAX_AUTOMATIC_FAILURES:
            self._restore_overlay_after_capture()
            retry_delay = 0.5 * (2 ** (self.consecutive_failures - 1))
            # Normal scheduler captures use change detection and would skip the
            # unchanged frame that just failed. Force the retry instead.
            self.last_request_at = time.monotonic() + retry_delay
            self.root.after(round(retry_delay * 1000), self._retry_failed_request)
            retained = "，已保留上一条译文" if self.has_translation else ""
            self._set_status(
                f"翻译暂时失败（{self.consecutive_failures}/{MAX_AUTOMATIC_FAILURES + 1}）："
                f"{error}{retained} · 将自动重试",
                active=False,
            )
            return
        self.running = False
        self.overlay.hide()
        self.has_translation = False
        self.start_button.configure(text=f"开始实时翻译  {TOGGLE_HOTKEY}")
        self.root.deiconify()
        self.root.lift()
        self._set_status(f"翻译已暂停：{error}", active=False)

    def close(self) -> None:
        try:
            self._sync_config()
        except Exception:
            pass
        self.running = False
        self.request_generation += 1
        self.refresh_after_busy = False
        self.hotkeys.stop()
        self.overlay.window.destroy()
        self.root.destroy()


def run() -> None:
    enable_dpi_awareness()
    mutex = acquire_instance_mutex()
    if mutex is None:
        ctypes.windll.user32.MessageBoxW(
            None,
            f"ScreenLingo 已在运行。请使用现有窗口或按 {TOGGLE_HOTKEY}/{CAPTURE_HOTKEY}。",
            "ScreenLingo",
            0x30,
        )
        return
    try:
        root = tk.Tk()
        ScreenLingoApp(root)
        root.mainloop()
    finally:
        release_instance_mutex(mutex)

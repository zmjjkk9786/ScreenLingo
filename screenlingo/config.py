from __future__ import annotations

import base64
import ctypes
import json
import math
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from ctypes import wintypes


APP_DIR = Path(os.environ.get("APPDATA", Path.home())) / "ScreenLingo"
CONFIG_PATH = APP_DIR / "config.json"
CURRENT_SCHEMA_VERSION = 11
NETWORK_MODES = ("自动（代理失败后直连）", "直连（忽略系统代理）", "手动代理")
OVERLAY_MODES = ("原位覆盖", "底部字幕")


def _number(value, default, minimum, maximum, caster):
    try:
        parsed = caster(value)
    except (TypeError, ValueError, OverflowError):
        parsed = default
    if isinstance(parsed, float) and not math.isfinite(parsed):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _boolean(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off", ""}:
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _text(value, default: str) -> str:
    return value.strip() if isinstance(value, str) and value.strip() else default


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _crypt_api_key(value: bytes, protect: bool) -> bytes:
    if os.name != "nt":
        raise OSError("API Key 加密保存需要 Windows DPAPI")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    blob_pointer = ctypes.POINTER(_DataBlob)
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    function.argtypes = [
        blob_pointer,
        ctypes.c_void_p,
        blob_pointer,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        blob_pointer,
    ]
    function.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    input_buffer = ctypes.create_string_buffer(value)
    input_blob = _DataBlob(
        len(value), ctypes.cast(input_buffer, ctypes.POINTER(ctypes.c_ubyte))
    )
    output_blob = _DataBlob()
    if not function(ctypes.byref(input_blob), None, None, None, None, 0, ctypes.byref(output_blob)):
        raise OSError(ctypes.get_last_error(), "Windows DPAPI 处理 API Key 失败")
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        kernel32.LocalFree(output_blob.pbData)


def protect_api_key(value: str) -> str:
    if not value:
        return ""
    encrypted = _crypt_api_key(value.encode("utf-8"), protect=True)
    return base64.b64encode(encrypted).decode("ascii")


def unprotect_api_key(value: str) -> str:
    if not value:
        return ""
    encrypted = base64.b64decode(value.encode("ascii"), validate=True)
    decrypted = _crypt_api_key(encrypted, protect=False)
    return decrypted.decode("utf-8")


@dataclass
class AppConfig:
    schema_version: int = CURRENT_SCHEMA_VERSION
    api_base: str = "https://api.openai.com/v1"
    model: str = "gpt-4.1-mini"
    network_mode: str = "自动（代理失败后直连）"
    proxy_url: str = ""
    source_language: str = "自动检测"
    target_language: str = "简体中文"
    interval_seconds: float = 0.5
    change_threshold: float = 12.0
    max_image_dimension: int = 1600
    region_x: int = 100
    region_y: int = 100
    region_width: int = 1280
    region_height: int = 720
    coordinate_system: str = ""
    overlay_mode: str = "底部字幕"
    font_size: int = 22
    auto_minimize: bool = True
    cost_saver: bool = True
    low_latency: bool = True
    local_ocr: bool = True
    use_window_capture: bool = False
    bound_window_title: str = ""
    bound_process_name: str = ""
    glossary: str = ""
    save_api_key: bool = False
    api_key_encrypted: str = ""
    mock_mode: bool = False

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> "AppConfig":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return cls()
        if not isinstance(data, dict):
            return cls()
        try:
            schema_version = int(data.get("schema_version", 0) or 0)
        except (TypeError, ValueError):
            schema_version = 0
        if schema_version < 6:
            data["low_latency"] = True
            try:
                data["interval_seconds"] = min(0.8, float(data.get("interval_seconds", 0.8)))
            except (TypeError, ValueError):
                data["interval_seconds"] = 0.8
            schema_version = 6
        if schema_version < 7:
            data["overlay_mode"] = "底部字幕"
            data["auto_minimize"] = True
            data["low_latency"] = False
            try:
                threshold = float(data.get("change_threshold", 12.0))
            except (TypeError, ValueError):
                threshold = 12.0
            data["change_threshold"] = max(12.0, min(18.0, threshold))
            schema_version = 7
        if schema_version < 8:
            data["schema_version"] = 8
            try:
                data["interval_seconds"] = min(0.8, float(data.get("interval_seconds", 0.8)))
            except (TypeError, ValueError):
                data["interval_seconds"] = 0.8
            schema_version = 8
        if schema_version < 9:
            data["low_latency"] = True
            try:
                data["interval_seconds"] = min(0.5, float(data.get("interval_seconds", 0.5)))
            except (TypeError, ValueError):
                data["interval_seconds"] = 0.5
            data["local_ocr"] = True
        defaults = cls()
        return cls(
            schema_version=CURRENT_SCHEMA_VERSION,
            api_base=_text(data.get("api_base"), defaults.api_base).rstrip("/"),
            model=_text(data.get("model"), defaults.model),
            network_mode=(
                data.get("network_mode")
                if data.get("network_mode") in NETWORK_MODES
                else defaults.network_mode
            ),
            proxy_url=data.get("proxy_url", "").strip()
            if isinstance(data.get("proxy_url", ""), str) else "",
            source_language=_text(data.get("source_language"), defaults.source_language),
            target_language=_text(data.get("target_language"), defaults.target_language),
            interval_seconds=_number(
                data.get("interval_seconds"), defaults.interval_seconds, 0.25, 10.0, float
            ),
            change_threshold=_number(
                data.get("change_threshold"), defaults.change_threshold, 0.0, 30.0, float
            ),
            max_image_dimension=_number(
                data.get("max_image_dimension"), defaults.max_image_dimension, 640, 4096, int
            ),
            region_x=_number(data.get("region_x"), defaults.region_x, -100_000, 100_000, int),
            region_y=_number(data.get("region_y"), defaults.region_y, -100_000, 100_000, int),
            region_width=_number(data.get("region_width"), defaults.region_width, 2, 20_000, int),
            region_height=_number(data.get("region_height"), defaults.region_height, 2, 20_000, int),
            coordinate_system=(
                "physical-v1" if data.get("coordinate_system") == "physical-v1" else ""
            ),
            overlay_mode=(
                data.get("overlay_mode")
                if data.get("overlay_mode") in OVERLAY_MODES else defaults.overlay_mode
            ),
            font_size=_number(data.get("font_size"), defaults.font_size, 12, 48, int),
            auto_minimize=_boolean(data.get("auto_minimize"), defaults.auto_minimize),
            cost_saver=_boolean(data.get("cost_saver"), defaults.cost_saver),
            low_latency=_boolean(data.get("low_latency"), defaults.low_latency),
            local_ocr=_boolean(data.get("local_ocr"), defaults.local_ocr),
            use_window_capture=_boolean(
                data.get("use_window_capture"), defaults.use_window_capture
            ),
            bound_window_title=(
                data.get("bound_window_title", "").strip()
                if isinstance(data.get("bound_window_title", ""), str) else ""
            ),
            bound_process_name=(
                data.get("bound_process_name", "").strip().casefold()
                if isinstance(data.get("bound_process_name", ""), str) else ""
            ),
            glossary=(
                data.get("glossary", "").strip()[:4000]
                if isinstance(data.get("glossary", ""), str) else ""
            ),
            save_api_key=_boolean(data.get("save_api_key"), defaults.save_api_key),
            api_key_encrypted=(
                data.get("api_key_encrypted", "")
                if isinstance(data.get("api_key_encrypted", ""), str) else ""
            ),
            mock_mode=_boolean(data.get("mock_mode"), defaults.mock_mode),
        )

    def save(self, path: Path = CONFIG_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(asdict(self), handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)

    def load_saved_api_key(self) -> str:
        if not self.save_api_key or not self.api_key_encrypted:
            return ""
        try:
            return unprotect_api_key(self.api_key_encrypted)
        except (OSError, ValueError, UnicodeError):
            return ""


def api_key_from_environment() -> str:
    return os.environ.get("SCREENLINGO_API_KEY") or os.environ.get("OPENAI_API_KEY", "")

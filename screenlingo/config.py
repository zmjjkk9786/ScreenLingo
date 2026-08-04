from __future__ import annotations

import base64
import ctypes
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from ctypes import wintypes


APP_DIR = Path(os.environ.get("APPDATA", Path.home())) / "ScreenLingo"
CONFIG_PATH = APP_DIR / "config.json"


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
    schema_version: int = 9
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
    save_api_key: bool = False
    api_key_encrypted: str = ""
    mock_mode: bool = False

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> "AppConfig":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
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
            data["schema_version"] = 9
            data["low_latency"] = True
            try:
                data["interval_seconds"] = min(0.5, float(data.get("interval_seconds", 0.5)))
            except (TypeError, ValueError):
                data["interval_seconds"] = 0.5
            data["local_ocr"] = True
        allowed = cls.__dataclass_fields__.keys()
        return cls(**{key: value for key, value in data.items() if key in allowed})

    def save(self, path: Path = CONFIG_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")

    def load_saved_api_key(self) -> str:
        if not self.save_api_key or not self.api_key_encrypted:
            return ""
        try:
            return unprotect_api_key(self.api_key_encrypted)
        except (OSError, ValueError, UnicodeError):
            return ""


def api_key_from_environment() -> str:
    return os.environ.get("SCREENLINGO_API_KEY") or os.environ.get("OPENAI_API_KEY", "")

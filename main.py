from __future__ import annotations

import ctypes
import os
import sys
import traceback
from pathlib import Path


def _show_startup_error(error: BaseException) -> None:
    app_dir = Path(os.environ.get("APPDATA", Path.home())) / "ScreenLingo"
    log_path = app_dir / "startup-error.log"
    try:
        app_dir.mkdir(parents=True, exist_ok=True)
        log_path.write_text(traceback.format_exc(), encoding="utf-8")
    except OSError:
        pass
    if isinstance(error, ModuleNotFoundError):
        guidance = (
            "请在 ScreenLingo 目录运行：\n"
            f'"{sys.executable}" -m pip install -r requirements.txt'
        )
    else:
        guidance = f"详细错误已写入：\n{log_path}"
    ctypes.windll.user32.MessageBoxW(
        None,
        f"ScreenLingo 启动失败：\n{error}\n\n{guidance}",
        "ScreenLingo 启动错误",
        0x10,
    )


def main() -> int:
    try:
        from screenlingo.ui import run

        run()
        return 0
    except Exception as exc:
        _show_startup_error(exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

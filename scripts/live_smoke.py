"""Run one real capture/OCR/API cycle using the saved ScreenLingo config.

This intentionally never prints or writes the API key. It is a maintainer smoke
test, not part of the normal GUI startup path.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from screenlingo import __version__
from screenlingo.capture import capture_region
from screenlingo.config import AppConfig, api_key_from_environment
from screenlingo.local_ocr import LocalOCREngine
from screenlingo.translator import Segment, VisionTranslator
from screenlingo.ui import effective_image_dimension, effective_request_timeout


def _translator(config: AppConfig, api_key: str) -> VisionTranslator:
    return VisionTranslator(
        config.api_base,
        api_key,
        config.model,
        timeout=effective_request_timeout(config.low_latency),
        network_mode=config.network_mode,
        proxy_url=config.proxy_url,
        cost_saver=config.cost_saver,
        low_latency=config.low_latency,
        persistent=True,
        subtitle_mode=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--text",
        action="append",
        help="translate exact test text instead of capturing the configured region; repeatable",
    )
    parser.add_argument(
        "--models",
        action="store_true",
        help="read and print the complete /models result before any requested translation",
    )
    args = parser.parse_args()
    config = AppConfig.load()
    api_key = api_key_from_environment() or config.load_saved_api_key()
    if not api_key:
        print("SKIP: no API key is available in the environment or encrypted config")
        return 2

    translator = _translator(config, api_key)
    print(
        f"ScreenLingo {__version__} | API host={urlsplit(config.api_base).netloc} | "
        f"model={config.model}"
    )
    if args.models:
        models = translator.list_models()
        print(f"MODELS ({len(models)}): " + ", ".join(models))
        if not args.text:
            return 0
    if args.text:
        for source in args.text:
            started = time.perf_counter()
            result = translator.translate_text(
                (Segment(source, "", 0, 0, 1000, 100),),
                config.source_language,
                config.target_language,
            )
            elapsed_ms = round((time.perf_counter() - started) * 1000)
            print(f"SOURCE: {source}")
            print(f"TRANSLATION: {result.segments[0].translation}")
            print(f"PASS: total={elapsed_ms} ms | network={translator.last_route}")
        return 0

    warmup_started = time.perf_counter()
    engine = LocalOCREngine()
    engine.warm_up()
    warmup_ms = round((time.perf_counter() - warmup_started) * 1000)
    started = time.perf_counter()
    frame = capture_region(
        config.region_x,
        config.region_y,
        config.region_width,
        config.region_height,
        effective_image_dimension(
            config.max_image_dimension, config.cost_saver, config.low_latency
        ),
    )
    lines, ocr_ms = engine.recognize(frame.png, limit=4 if config.low_latency else 8)
    utterance = " ".join(line.text.strip() for line in lines if line.text.strip())
    print(
        f"OCR backend={engine.backend} | warmup={warmup_ms} ms | "
        f"capture={frame.width}x{frame.height} | hot OCR={ocr_ms} ms"
    )
    if not utterance:
        print("SKIP: no active text was recognized in the configured region")
        return 3

    result = translator.translate_text(
        (Segment(utterance, "", 0, 0, 1000, 100),),
        config.source_language,
        config.target_language,
    )
    elapsed_ms = round((time.perf_counter() - started) * 1000)
    print(f"SOURCE: {utterance}")
    print(f"TRANSLATION: {result.segments[0].translation}")
    print(
        f"PASS: total={elapsed_ms} ms | translation={result.translation_ms} ms | "
        f"network={translator.last_route}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

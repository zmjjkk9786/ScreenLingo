"""Run one real capture/OCR/API cycle using the saved ScreenLingo config.

This intentionally never prints or writes the API key. It is a maintainer smoke
test, not part of the normal GUI startup path.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from screenlingo import __version__
from screenlingo.capture import CapturedFrame, capture_region, find_window_region
from screenlingo.config import AppConfig, api_key_from_environment
from screenlingo.local_ocr import LocalOCREngine, normalized_focus_box, pixel_focus_box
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
        glossary=config.glossary,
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
    parser.add_argument(
        "--window-title",
        help="capture the full client area of this open window instead of fixed coordinates",
    )
    parser.add_argument(
        "--image",
        type=Path,
        help="use a saved PNG/JPEG frame without reading or changing the desktop",
    )
    parser.add_argument(
        "--model",
        help="temporarily benchmark a model without changing the saved selection",
    )
    parser.add_argument(
        "--max-dimension",
        type=int,
        help="temporarily override the capture long-side pixel limit",
    )
    parser.add_argument(
        "--ocr-only",
        action="store_true",
        help="stop after local OCR without sending recognized text to the API",
    )
    parser.add_argument(
        "--benchmark-focus",
        action="store_true",
        help="run a second OCR pass on the learned adaptive text band",
    )
    args = parser.parse_args()
    if args.image and args.window_title:
        parser.error("--image and --window-title cannot be used together")
    config = AppConfig.load()
    if args.model:
        config.model = args.model.strip()
    if args.max_dimension:
        config.max_image_dimension = max(320, min(4096, args.max_dimension))
    print(
        f"ScreenLingo {__version__} | API host={urlsplit(config.api_base).netloc} | "
        f"model={config.model}"
    )
    translator = None
    if args.models or args.text or not args.ocr_only:
        api_key = api_key_from_environment() or config.load_saved_api_key()
        if not api_key:
            print("SKIP: no API key is available in the environment or encrypted config")
            return 2
        translator = _translator(config, api_key)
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
    window_region = None
    if args.image:
        if not args.image.is_file():
            parser.error(f"image does not exist: {args.image}")
        png = args.image.read_bytes()
        decoded = engine.cv2.imdecode(
            engine.np.frombuffer(png, dtype=engine.np.uint8),
            engine.cv2.IMREAD_COLOR,
        )
        if decoded is None:
            parser.error(f"OpenCV could not decode: {args.image}")
        ok, encoded = engine.cv2.imencode(".png", decoded)
        if not ok:
            parser.error(f"OpenCV could not normalize image as PNG: {args.image}")
        frame = CapturedFrame(
            encoded.tobytes(), decoded.shape[1], decoded.shape[0], ()
        )
        capture_source = f"saved-image:{args.image.name}"
        capture_dimension = max(frame.width, frame.height)
    else:
        capture_title = args.window_title or (
            config.bound_window_title if config.use_window_capture else ""
        )
        capture_process = (
            config.bound_process_name
            if not args.window_title and config.use_window_capture else ""
        )
        window_region = (
            find_window_region(capture_title, process_name=capture_process)
            if capture_title or capture_process else None
        )
        if capture_title and window_region is None:
            print(f"SKIP: bound window is unavailable: {capture_title}")
            return 4
        capture_x, capture_y, capture_width, capture_height = (
            (window_region.x, window_region.y, window_region.width, window_region.height)
            if window_region is not None
            else (
                config.region_x, config.region_y,
                config.region_width, config.region_height,
            )
        )
        capture_dimension = effective_image_dimension(
            config.max_image_dimension, config.cost_saver, config.low_latency
        )
        if window_region is not None and config.low_latency:
            capture_dimension = min(capture_dimension, 720)
        frame = capture_region(
            capture_x,
            capture_y,
            capture_width,
            capture_height,
            capture_dimension,
        )
        capture_source = "window" if window_region is not None else "fixed-region"
    lines, ocr_ms = engine.recognize(frame.png, limit=4 if config.low_latency else 8)
    if not lines and window_region is not None and capture_dimension < 960:
        frame = capture_region(
            capture_x, capture_y, capture_width, capture_height,
            min(config.max_image_dimension, 960),
        )
        lines, fallback_ocr_ms = engine.recognize(
            frame.png, limit=4 if config.low_latency else 8
        )
        ocr_ms += fallback_ocr_ms
    utterance = " ".join(line.text.strip() for line in lines if line.text.strip())
    print(
        f"OCR backend={engine.backend} | warmup={warmup_ms} ms | "
        f"capture={frame.width}x{frame.height} | hot OCR={ocr_ms} ms | "
        f"source={capture_source}"
    )
    if not utterance:
        print("SKIP: no active text was recognized in the configured region")
        return 3
    if args.benchmark_focus:
        normalized = normalized_focus_box(lines, frame.width, frame.height)
        focus = pixel_focus_box(normalized, frame.width, frame.height)
        focus_samples = []
        focused_lines = ()
        for _ in range(5):
            focused_lines, focused_ms = engine.recognize(
                frame.png,
                limit=4 if config.low_latency else 8,
                focus_box=focus,
            )
            focus_samples.append(focused_ms)
        focused_text = " ".join(
            line.text.strip() for line in focused_lines if line.text.strip()
        )
        print(
            f"FOCUS box={focus} | OCR samples={focus_samples} ms | "
            f"median={round(statistics.median(focus_samples))} ms | "
            f"source={focused_text or '<empty>'}"
        )
    if args.ocr_only:
        print(f"SOURCE: {utterance}")
        print("PASS: OCR only; no text was sent to the API")
        return 0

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

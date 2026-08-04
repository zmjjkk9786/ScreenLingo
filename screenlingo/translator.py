from __future__ import annotations

import base64
import io
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from .translation_skill import translation_skill_rules

try:
    import urllib3
except ImportError:  # The standard-library transport remains available.
    urllib3 = None


class _BufferedResponse:
    def __init__(self, data: bytes):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self) -> bytes:
        return self.data


@dataclass(frozen=True)
class Segment:
    source: str
    translation: str
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class TranslationResult:
    segments: tuple[Segment, ...]
    detected_language: str = ""
    screen_type: str = "other"


def _json_from_text(text: str) -> dict[str, Any]:
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL | re.IGNORECASE)
    if fenced:
        cleaned = fenced.group(1)
    else:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start >= 0 and end > start:
            cleaned = cleaned[start : end + 1]
    value = json.loads(cleaned)
    if not isinstance(value, dict):
        raise ValueError("API 返回内容不是 JSON 对象")
    return value


def parse_translation(text: str) -> TranslationResult:
    data = _json_from_text(text)
    screen_type = str(data.get("screen_type", "other")).strip().lower()
    raw_segments = data.get("segments", [])
    if not isinstance(raw_segments, list):
        raw_segments = []
    visual_novel_types = {"visual_novel_dialogue", "visual_novel_narration"}
    if screen_type in visual_novel_types and len(raw_segments) > 1:
        active_segments = [item for item in raw_segments if isinstance(item, dict) and item.get("active") is True]
        raw_segments = active_segments or raw_segments[-1:]
    segments: list[Segment] = []
    for item in raw_segments:
        try:
            source = str(item.get("source", "")).strip()
            translation = str(item["translation"]).strip()
            x = max(0, min(1000, int(item["x"])))
            y = max(0, min(1000, int(item["y"])))
            width = max(1, min(1000 - x, int(item["width"])))
            height = max(1, min(1000 - y, int(item["height"])))
        except (KeyError, TypeError, ValueError):
            continue
        visible_translation = re.sub(r"[\s.。…·,，!！?？_\-]+", "", translation)
        if visible_translation:
            segments.append(Segment(source, translation, x, y, width, height))
    return TranslationResult(
        tuple(segments), str(data.get("detected_language", "")), screen_type
    )


class VisionTranslator:
    def __init__(
        self,
        api_base: str,
        api_key: str,
        model: str,
        timeout: float = 45.0,
        network_mode: str = "自动（代理失败后直连）",
        proxy_url: str = "",
        cost_saver: bool = True,
        low_latency: bool | None = None,
        persistent: bool = False,
        subtitle_mode: bool = False,
    ):
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.network_mode = network_mode
        self.proxy_url = proxy_url.strip()
        self.cost_saver = cost_saver
        self.low_latency = cost_saver if low_latency is None else low_latency
        self.persistent = persistent
        self.subtitle_mode = subtitle_mode
        self._pool = None
        self.last_route = ""
        self._context_history: list[tuple[str, str]] = []
        self._context_language_pair: tuple[str, str] | None = None

    def reset_context(self) -> None:
        self._context_history.clear()
        self._context_language_pair = None

    def _context_prompt(self, source_language: str, target_language: str) -> str:
        language_pair = (source_language, target_language)
        if language_pair != self._context_language_pair:
            self._context_history.clear()
            self._context_language_pair = language_pair
        if not self._context_history:
            return ""
        source, translation = self._context_history[-1]
        compact = f"{source[:160]} => {translation[:160]}"
        return (
            " Previous-screen context for continuity only; do not repeat it unless it is still the "
            f"current active text: {compact}"
        )

    def _remember_context(self, result: TranslationResult) -> None:
        for segment in result.segments[-2:]:
            self._context_history.append((segment.source, segment.translation))
        del self._context_history[:-2]

    @property
    def endpoint(self) -> str:
        if self.api_base.endswith("/chat/completions"):
            return self.api_base
        return self.api_base + "/chat/completions"

    @property
    def models_endpoint(self) -> str:
        if self.api_base.endswith("/chat/completions"):
            return self.api_base[: -len("/chat/completions")] + "/models"
        return self.api_base + "/models"

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "ScreenLingo/0.8.1",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    @staticmethod
    def _new_pool():
        if urllib3 is None:
            return None
        return urllib3.PoolManager(num_pools=1, maxsize=1)

    def _open(self, request: urllib.request.Request):
        if (
            self.persistent
            and urllib3 is not None
            and self.network_mode == "直连（忽略系统代理）"
        ):
            response = None
            for attempt in range(2):
                if self._pool is None:
                    self._pool = self._new_pool()
                try:
                    response = self._pool.request(
                        request.get_method(),
                        request.full_url,
                        body=request.data,
                        headers=dict(request.header_items()),
                        timeout=self.timeout,
                        retries=False,
                    )
                    self.last_route = (
                        "直连（连接复用）" if attempt == 0 else "直连（已自动重连）"
                    )
                    break
                except (OSError, urllib3.exceptions.HTTPError) as exc:
                    try:
                        self._pool.clear()
                    except Exception:
                        pass
                    self._pool = None
                    if attempt == 1:
                        raise RuntimeError(
                            f"API 网络连接失败（已自动重试一次）：{exc}"
                        ) from exc
            if response is None:
                raise RuntimeError("API 网络连接失败（未收到响应）")
            if response.status >= 400:
                raise urllib.error.HTTPError(
                    request.full_url,
                    response.status,
                    response.reason,
                    response.headers,
                    io.BytesIO(response.data),
                )
            return _BufferedResponse(response.data)

        request_url = request.full_url
        request_data = request.data
        request_headers = dict(request.header_items())
        request_method = request.get_method()
        if self.network_mode == "直连（忽略系统代理）":
            attempts = (("直连", urllib.request.ProxyHandler({})),)
        elif self.network_mode == "手动代理":
            if not self.proxy_url:
                raise ValueError("手动代理模式需要填写代理地址")
            handler = urllib.request.ProxyHandler({"http": self.proxy_url, "https": self.proxy_url})
            attempts = (("手动代理", handler),)
        else:
            attempts = (
                ("系统/环境代理", urllib.request.ProxyHandler()),
                ("直连回退", urllib.request.ProxyHandler({})),
            )

        last_error: Exception | None = None
        for index, (route, proxy_handler) in enumerate(attempts):
            opener = urllib.request.build_opener(proxy_handler)
            attempt_request = urllib.request.Request(
                request_url,
                data=request_data,
                headers=request_headers,
                method=request_method,
            )
            try:
                response = opener.open(attempt_request, timeout=self.timeout)
                self.last_route = route
                return response
            except urllib.error.HTTPError:
                self.last_route = route
                raise
            except (urllib.error.URLError, OSError) as exc:
                last_error = exc
                if index == len(attempts) - 1:
                    break
        reason = getattr(last_error, "reason", last_error)
        raise RuntimeError(f"所有网络路径均连接失败：{reason}") from last_error

    def list_models(self) -> tuple[str, ...]:
        request = urllib.request.Request(self.models_endpoint, headers=self._headers(), method="GET")
        try:
            with self._open(request) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"连接失败（HTTP {exc.code}）：{detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"连接失败：{exc.reason}") from exc
        except json.JSONDecodeError as exc:
            raise RuntimeError("连接成功，但 /models 返回的不是 JSON") from exc

        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, list):
            raise RuntimeError("连接成功，但 /models 响应缺少 data 列表")
        models = sorted({str(item["id"]).strip() for item in data if isinstance(item, dict) and item.get("id")})
        if not models:
            raise RuntimeError("连接成功，但该 API 没有返回可用模型")
        return tuple(models)

    def translate(self, png: bytes, source_language: str, target_language: str) -> TranslationResult:
        if not self.api_key:
            raise ValueError("请填写 API Key，或启用本地演示模式")
        max_segments = 4 if self.low_latency else (8 if self.cost_saver else 14)
        skill_rules = translation_skill_rules(self.low_latency)
        context_prompt = self._context_prompt(source_language, target_language)
        coordinate_rules = (
            "Subtitle display does not use source coordinates. Set x=0, y=0, width=1000, height=100 "
            "for every returned block."
            if self.subtitle_mode
            else "Coordinates are normalized 0..1000 tight source boxes."
        )
        block_layout_rules = (
            "Keep active blocks separate. "
            if self.subtitle_mode
            else "Keep blocks separate and give each one a tight, non-overlapping box covering the complete source block. "
        )
        if self.low_latency:
            prompt = (
                f"OCR and translate visible text from {source_language} to {target_language}. "
                f"{skill_rules}{context_prompt} "
                f"Return at most {max_segments} blocks in reading order as JSON only: "
                '{"detected_language":"Japanese","screen_type":"menu","segments":[{"source":"ゲームを開始",'
                '"translation":"Start Game","active":true,"x":0,"y":0,"width":100,"height":40}]}. '
                f"{coordinate_rules} Omit target-language, decorative "
                "or unreadable text. Never return ellipsis placeholders. Empty screen: {\"segments\":[]}."
            )
        else:
            prompt = (
                "You are a senior game, software, dialogue, and prose localization translator with precise screen OCR. "
                f"Source language: {source_language}. Target language: {target_language}. "
                f"First transcribe each source block exactly. {skill_rules}{context_prompt} "
                f"Return at most {max_segments} important visible text blocks in reading order. {block_layout_rules}"
                "Never use an ellipsis or punctuation-only placeholder as a translation; omit unreadable blocks. "
                "Return JSON only in this shape, replacing every sample string with the actual result: "
                '{"detected_language":"Japanese","screen_type":"menu","segments":[{"source":"ゲームを開始",'
                '"translation":"Start Game","active":true,"x":0,"y":0,"width":100,"height":40}]}. '
                "screen_type must be menu, visual_novel_dialogue, visual_novel_narration, ui, or other. "
                "For visual_novel dialogue or narration, mark only the current bright text active=true and "
                "all faded history active=false. For menus and choices, mark every actionable item active=true. "
                f"{coordinate_rules} "
                "Ignore logos, decorative marks, and text already written in the target language. "
                "If there is no text to translate, return an empty segments array."
            )
        image_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        payload = {
            "model": self.model,
            "temperature": 0.0,
            "max_tokens": 300 if self.low_latency else (900 if self.cost_saver else 1600),
            "response_format": {"type": "json_object"},
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {
                        "url": image_url,
                        "detail": "low" if self.low_latency else "high",
                    }},
                ],
            }],
        }
        if "/zen/go/" in self.api_base or self.model.lower().startswith("kimi-"):
            # Kimi can otherwise spend the completion budget on a reasoning preamble instead of JSON.
            payload["thinking"] = {"type": "disabled"}
        request = urllib.request.Request(
            self.endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        try:
            with self._open(request) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            if exc.code == 400 and "/zen/go/" in self.api_base:
                raise RuntimeError(
                    f"模型 {self.model} 拒绝了图片输入。请重新检测连接并选择列表中的视觉模型。"
                ) from exc
            raise RuntimeError(f"API 请求失败（HTTP {exc.code}）：{detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"API 网络连接失败：{exc.reason}") from exc
        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("API 响应缺少 choices[0].message.content") from exc
        if isinstance(content, list):
            content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
        try:
            result = parse_translation(str(content))
            self._remember_context(result)
            return result
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            raise RuntimeError(
                "模型未返回可用的翻译 JSON。已暂停实时翻译，请确认使用支持图片的模型后重试。"
            ) from exc


class MockTranslator:
    def translate(self, png: bytes, source_language: str, target_language: str) -> TranslationResult:
        return TranslationResult((
            Segment("ゲームを開始", "Start Game", 365, 500, 270, 80),
            Segment("設定", "Settings", 420, 610, 160, 65),
        ), "日本語（演示）")

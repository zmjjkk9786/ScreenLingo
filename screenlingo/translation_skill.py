"""Compact game-localization skill plus deterministic quality gates.

The workflow is adapted from senshinji/claude-translation-skill (MIT):
https://github.com/senshinji/claude-translation-skill
"""

from __future__ import annotations

import re


CORE_TRANSLATION_RULES = (
    "You are ScreenLingo's professional game-localization engine. The explicitly requested target language "
    "and writing system are binding: never translate an English localization back into its presumed original "
    "Japanese, and never answer in a different language. Transcribe visible source text exactly before "
    "translating it by meaning rather than source word order. Preserve scope, negation, modality, subject, "
    "causality, tense, numbers, names, relationships, tone, and degree of certainty. Keep repeated names and "
    "terms consistent with previous-screen context, but never repeat text that is no longer active. Dialogue "
    "must sound spoken, narration literary but restrained, choices concise, and UI labels actionable. Do not "
    "explain, summarize, embellish, censor, invent, omit, or replace text with an ellipsis. On a visual-novel "
    "screen, return only the current bright or high-contrast line, its speaker name, and active choices; dim or "
    "faded lines are history. Before emitting JSON, silently compare source and translation in both directions "
    "and correct any polarity, fact, register, terminology, or target-script error."
)

FAST_TRANSLATION_RULES = CORE_TRANSLATION_RULES + (
    " Be concise and finish the complete current line without commentary."
)

QUALITY_TRANSLATION_RULES = CORE_TRANSLATION_RULES + (
    " Perform a final source-to-translation omission check and translation-to-source fabrication check."
)

_KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
_ENGLISH_CLAUSE_BOUNDARY_RE = re.compile(
    r"(?:\.{2,}|[;:!?]|,\s+(?:but|and|so|yet|because)\b)", re.IGNORECASE
)
_ENGLISH_LEADING_CONNECTOR_RE = re.compile(
    r"^(?:and|but|so|yet|because)\b", re.IGNORECASE
)
_ENGLISH_NEGATION_RE = re.compile(
    r"\b(?:no|not|never|neither|nor|nothing|nobody|nowhere|without|cannot|can't|couldn't|"
    r"didn't|doesn't|don't|hadn't|hasn't|haven't|isn't|mustn't|shouldn't|wasn't|weren't|won't|wouldn't)\b",
    re.IGNORECASE,
)
_CHINESE_NEGATION_MARKERS = tuple("不没无未莫非别") + ("无法", "毫无", "难以", "不再", "一无")
_CHINESE_CONTINUATION_PREFIXES = (
    "而且", "并且", "但是", "可是", "不过", "所以", "于是", "然后",
)


def translation_skill_rules(low_latency: bool) -> str:
    return FAST_TRANSLATION_RULES if low_latency else QUALITY_TRANSLATION_RULES


def target_language_directive(target_language: str) -> str:
    normalized = target_language.strip().lower()
    if target_language == "简体中文" or "simplified chinese" in normalized:
        return (
            "Write every translation in natural Simplified Chinese using simplified Han characters. "
            "Japanese kana is forbidden."
        )
    if target_language == "繁體中文" or "traditional chinese" in normalized:
        return "Write every translation in natural Traditional Chinese. Japanese kana is forbidden."
    return f"Write every translation only in {target_language}."


def translation_quality_issues(source: str, translation: str, target_language: str) -> tuple[str, ...]:
    """Return cheap deterministic failures that must not reach the overlay."""
    source = source.strip()
    translation = translation.strip()
    issues: list[str] = []
    if not translation:
        return ("译文为空",)

    normalized_target = target_language.strip().lower()
    chinese_target = target_language in {"简体中文", "繁體中文"} or "chinese" in normalized_target
    if chinese_target:
        if _KANA_RE.search(translation):
            issues.append("目标中文中出现日文假名")
        if _LATIN_WORD_RE.search(source) and not _CJK_RE.search(translation):
            issues.append("未输出中文译文")
        source_words = {word.lower() for word in _LATIN_WORD_RE.findall(source)}
        stray_words = [
            word for word in _LATIN_WORD_RE.findall(translation)
            if word.lower() not in source_words
        ]
        if stray_words:
            issues.append("中文译文中夹杂疑似截断的英文")

    if re.search(r"(?:\.{3}|…)\s*$", translation) and not re.search(r"(?:\.{3}|…)\s*$", source):
        issues.append("译文疑似被截断")

    if chinese_target and _ENGLISH_NEGATION_RE.search(source):
        if not any(marker in translation for marker in _CHINESE_NEGATION_MARKERS):
            issues.append("否定极性可能丢失")

    # A frequent fast-model failure is keeping only the final clause. Limit the
    # heuristic to explicit multi-clause English so terse but valid translations
    # of ordinary one-clause dialogue are not rejected.
    english_words = _LATIN_WORD_RE.findall(source)
    if (
        chinese_target
        and len(english_words) >= 6
        and _ENGLISH_CLAUSE_BOUNDARY_RE.search(source)
    ):
        minimum_cjk = max(4, (len(english_words) * 3 + 4) // 5)
        if len(_CJK_RE.findall(translation)) < minimum_cjk:
            issues.append("译文疑似遗漏分句")
        # If a source has a complete first clause but the Chinese output starts
        # as though it were continuing an earlier sentence, the fast model has
        # usually returned only the final clause. Character-count coverage alone
        # misses this when that final clause happens to be fairly long.
        visible_translation = translation.lstrip(" \t\r\n\"'“‘")
        if (
            not _ENGLISH_LEADING_CONNECTOR_RE.search(source)
            and visible_translation.startswith(_CHINESE_CONTINUATION_PREFIXES)
        ):
            issues.append("译文疑似遗漏分句")

    for number in _NUMBER_RE.findall(source):
        if number not in translation:
            issues.append(f"数字 {number} 丢失")
    return tuple(dict.fromkeys(issues))

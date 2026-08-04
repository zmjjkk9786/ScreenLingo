"""Compact real-time adaptation of a professional translation-quality workflow.

The quality gates are adapted from senshinji/claude-translation-skill (MIT):
https://github.com/senshinji/claude-translation-skill
"""

from __future__ import annotations


FAST_TRANSLATION_RULES = (
    "Translate by meaning and screen context, never word by word. Keep names, numbers, variables, "
    "speaker intent and repeated terminology consistent. UI labels must be short and actionable; "
    "dialogue must preserve tone. On visual-novel screens, translate only the current bright dialogue "
    "or narration and omit dim or faded dialogue history. Do not invent or omit information."
)

QUALITY_TRANSLATION_RULES = (
    "Apply this professional localization workflow silently. Classify each block as UI, dialogue, "
    "narrative, system message, or technical text, then use natural target-language conventions for "
    "that register instead of literal source syntax. Keep established names and repeated terminology "
    "consistent; conservatively transliterate unknown proper nouns. Preserve every fact, relationship, "
    "number, date, variable, unit, speaker intent, tone, and degree of certainty. Never add explanation, "
    "padding, or facts absent from the source. Before returning, perform both checks: source to translation "
    "for omissions, then translation back to source for fabrication or meaning drift. Explicitly verify every "
    "negation (including contractions such as can't, couldn't, didn't, and won't), modal verb, subject, number, "
    "and comparison; never reverse positive/negative meaning or possibility/certainty. Correct terminology, "
    "grammar, fluency, and register without changing meaning. UI labels should be concise and actionable; "
    "dialogue should sound spoken; prose should read as coherent native writing. On visual-novel screens, "
    "translate the current bright or high-contrast dialogue, narration, speaker name, and active choices. "
    "Omit dim or faded previous dialogue already retained on screen."
)


def translation_skill_rules(low_latency: bool) -> str:
    return FAST_TRANSLATION_RULES if low_latency else QUALITY_TRANSLATION_RULES

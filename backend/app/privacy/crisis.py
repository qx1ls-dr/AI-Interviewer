"""Проверка короткого списка кризисных фраз без вызова LLM."""

import re

CRISIS_PATTERNS = (
    re.compile(r"\bсамоубийств\w*\b", re.IGNORECASE),
    re.compile(r"\bсуицид\w*\b", re.IGNORECASE),
    re.compile(r"\bне хочу (?:больше |дальше )?жить\b", re.IGNORECASE),
    re.compile(r"(?<!не )\bхочу умереть\b", re.IGNORECASE),
    re.compile(r"\bпокончу с собой\b", re.IGNORECASE),
    re.compile(r"\bне вижу смысла жить\b", re.IGNORECASE),
)

CRISIS_MESSAGE = (
    "Спасибо, что сообщили об этом. Интервью завершено. "
    "Пожалуйста, обратитесь в психологическую службу ГУАП."
)


def contains_crisis_phrase(text: str) -> bool:
    text = " ".join(text.lower().split())
    return any(pattern.search(text) for pattern in CRISIS_PATTERNS)

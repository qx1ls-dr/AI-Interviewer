"""Локальная очистка прямых идентификаторов перед сохранением и запросами к LLM."""

import csv
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from threading import Lock

from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import Settings

_LINK = re.compile(
    r"\b(?:https?://|tg://|www\.|(?:m\.)?(?:vk\.com|vk\.ru|vk\.cc|t\.me|telegram\.me|"
    r"telegram\.dog|instagram\.com|facebook\.com|ok\.ru|tiktok\.com|wa\.me|"
    r"discord\.gg|x\.com|twitter\.com|max\.ru)/)[^\s<>]+",
    re.IGNORECASE,
)
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.[^\W\d_]{2,}\b")
_HANDLE = re.compile(r"(?<!\w)@[\w.-]*\w")
_PHONE = re.compile(
    r"(?<!\w)(?:(?:\+?[78][\s(.-]*)?\(?[3489]\d{2}[\s).-]*\d{3}[\s.-]*\d{2}[\s.-]*\d{2}"
    r"|\+\d(?:[\s().-]*\d){7,14})(?!\d)"
)
_ID_PREFIX = r"(?:номер\s*|№\s*|N[oº]?[.]?\s*)?"
_ID_SEPARATOR = r"\s*[:#№-]?\s*"
_STUDENT_CARD = re.compile(
    r"(?<!\w)" + _ID_PREFIX + r"(?:студ(?:енческ\w*|[.])?\s*(?:билет\w*|бил[.]?)|студенческ\w*|"
    r"зач[её]т(?:к\w*|н\w*\s+книжк\w*)|student\s*id)"
    + _ID_SEPARATOR
    + _ID_PREFIX
    + r"(?:[a-zа-яё]{1,6}[-/ ]?)?\d{2,16}(?:[-/ ]\d{1,12}){0,3}[a-zа-яё]?(?!\w)",
    re.IGNORECASE,
)
_GROUP_NUMBER = r"\d{1,5}[А-ЯЁA-Z]{0,3}(?:[-/–‑](?:\d{1,4}[А-ЯЁA-Z]?|[А-ЯЁA-Z]{1,3})){0,3}"
_GROUP = re.compile(
    r"(?<!\w)(?:групп(?:а|ы|е|у|ой|ою|ам|ах|ами)?|гр\.?)"
    + _ID_SEPARATOR
    + _ID_PREFIX
    + r"(?:[А-ЯЁA-Z]{1,8}(?:\d[А-ЯЁA-Z])?[-/–‑ ]?)?"
    + _GROUP_NUMBER
    + r"(?!\w)",
    re.IGNORECASE,
)
_GROUP_CODE = re.compile(
    r"(?<!\w)(?:[А-ЯЁA-Z]{1,8}(?:\d[А-ЯЁA-Z])?[-/–‑]?"
    + _GROUP_NUMBER
    + r"|\d{3,5}[А-ЯЁA-Z]{1,3})(?!\w)"
)
_LONG_NUMBER = re.compile(r"(?<!\w)\d{6,12}(?!\w)")
_WORD = re.compile(r"(?<!\w)[^\W\d_]+(?:-[^\W\d_]+)*(?!\w)")
_INDIRECT = re.compile(
    r"\b(?:меня\s+зовут|мо[её]\s+имя)\b[^,\n.!?;]*|"
    r"\b(?:я\s+единственн(?:ый|ая)|единственн(?:ый|ая)\s+"
    r"(?:в\s+(?:группе|потоке)|студент(?:ка)?))\b[^\n.!?]*",
    re.IGNORECASE,
)
_LABEL = re.compile(r"\[(?:ИМЯ|ГОРОД|ОРГАНИЗАЦИЯ|ГРУППА|СТУДБИЛЕТ|EMAIL|ТЕЛЕФОН|ССЫЛКА|СКРЫТО)\]")
_NER_LABELS = {"PER": "[ИМЯ]", "LOC": "[ГОРОД]", "ORG": "[ОРГАНИЗАЦИЯ]"}


def _normalize(word: str) -> str:
    return word.casefold().replace("ё", "е")


def _name_forms(word: str) -> set[str]:
    """Частые падежные формы. Нерегулярные варианты можно указать в CSV явно."""
    forms = {word}
    for ending, inflections in (
        ("ая", "ой ую ою ей"),
        ("ий", "ия ию ием ии ого ому им ом"),
        ("ый", "ого ому ым ом"),
        ("а", "ы и е у ой ей ою"),
        ("я", "и е ю ей ею"),
        ("й", "я ю ем е"),
        ("ь", "я ю ем е и ью"),
    ):
        if word.endswith(ending):
            forms.update(word[: -len(ending)] + suffix for suffix in inflections.split())
            break
    else:
        if re.search(r"[бвгджзклмнпрстфхцчшщ]$", word):
            forms.update(word + suffix for suffix in ("а", "у", "ом", "ым", "ем", "е"))
    return forms


def _read_names(path: str) -> frozenset[str]:
    names: set[str] = set()
    headers = {"фио", "фамилия", "имя", "отчество", "name", "surname", "patronymic"}
    try:
        with Path(path).open(encoding="utf-8-sig", newline="") as file:
            sample = file.read(4096)
            file.seek(0)
            delimiter = max(",;\t", key=sample.count)
            for row in csv.reader(file, delimiter=delimiter, strict=True):
                for field in row:
                    for match in _WORD.finditer(field):
                        word = _normalize(match.group())
                        if len(word) > 1 and word not in headers:
                            names.update(_name_forms(word))
    except (OSError, UnicodeError, csv.Error):
        raise RuntimeError("Не удалось прочитать BLOCKED_NAMES_CSV в формате UTF-8") from None
    if not names:
        raise RuntimeError("В BLOCKED_NAMES_CSV нет имён")
    return frozenset(names)


@cache
def _load_ner() -> Callable[[str], str]:
    try:
        from natasha import Doc, NewsEmbedding, NewsNERTagger, Segmenter

        segmenter = Segmenter()
        tagger = NewsNERTagger(NewsEmbedding())
        lock = Lock()

        def redact(text: str) -> str:
            # Метки могут быть приняты за организации. Пробелы сохраняют индексы текста.
            raw = _LABEL.sub(lambda match: " " * len(match.group()), text)
            if not raw.strip():
                return text
            doc = Doc(raw)
            with lock:
                doc.segment(segmenter)
                doc.tag_ner(tagger)
            for span in reversed(doc.spans):
                if span.type in _NER_LABELS:
                    text = text[: span.start] + _NER_LABELS[span.type] + text[span.stop :]
            return text

        if "[ГОРОД]" not in redact("Я живу в Москве."):
            raise RuntimeError
        return redact
    except Exception:
        raise RuntimeError("Не удалось запустить локальное распознавание имён Natasha") from None


@dataclass(frozen=True)
class Redactor:
    names: frozenset[str] = frozenset()
    ner: Callable[[str], str] | None = None

    def __call__(self, text: str) -> str:
        text = _LINK.sub("[ССЫЛКА]", text)
        text = _EMAIL.sub("[EMAIL]", text)
        text = _HANDLE.sub("[ССЫЛКА]", text)
        text = _INDIRECT.sub("[СКРЫТО]", text)
        text = _STUDENT_CARD.sub("[СТУДБИЛЕТ]", text)
        text = _PHONE.sub("[ТЕЛЕФОН]", text)
        text = _GROUP.sub("[ГРУППА]", text)
        text = _GROUP_CODE.sub("[ГРУППА]", text)
        text = _LONG_NUMBER.sub("[СТУДБИЛЕТ]", text)
        if self.ner is not None:
            try:
                text = self.ner(text)
            except Exception:
                # Не продолжаем с частично очищенным текстом и не пишем ответ в лог.
                raise RuntimeError("Ошибка локального обезличивания текста") from None
        if self.names:
            text = _WORD.sub(
                lambda m: "[ИМЯ]" if _normalize(m.group()) in self.names else m.group(), text
            )
        return text


def configure_privacy(settings: Settings) -> Redactor:
    names = _read_names(settings.blocked_names_csv) if settings.blocked_names_csv else frozenset()
    ner = _load_ner() if settings.app_env in {"pilot", "production"} else None
    return Redactor(names, ner)


_default = Redactor()
_current: ContextVar[Redactor] = ContextVar("redactor", default=_default)


@contextmanager
def privacy_scope(redactor: Redactor) -> Iterator[None]:
    token = _current.set(redactor)
    try:
        yield
    finally:
        _current.reset(token)


class PrivacyMiddleware:
    """Свой набор фильтров у каждого приложения, включая работу в пуле потоков."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        with privacy_scope(scope["app"].state.redactor):
            await self.app(scope, receive, send)


def anonymize_text(text: str) -> str:
    return _current.get()(text)

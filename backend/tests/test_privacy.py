import asyncio
from collections.abc import Sequence

from app.interview.engine import formulate_question
from app.llm.fake import FakeProvider
from app.llm.provider import ChatMessage
from app.privacy.anonymize import anonymize_text
from app.privacy.crisis import contains_crisis_phrase


class RecordingFakeProvider(FakeProvider):
    def __init__(self) -> None:
        super().__init__(["Что вам запомнилось?"])
        self.messages: list[ChatMessage] = []

    async def get_response(self, messages: Sequence[ChatMessage]) -> str:
        self.messages = list(messages)
        return await super().get_response(messages)


def test_anonymize_email_phone_social_link_and_group() -> None:
    text = (
        "Напишите student@example.com, позвоните +7 (900) 123-45-67, "
        "профиль https://vk.com/student и группа 4618."
    )

    anonymized = anonymize_text(text)

    assert "[EMAIL]" in anonymized
    assert "[ТЕЛЕФОН]" in anonymized
    assert "[ССЫЛКА]" in anonymized
    assert "[ГРУППА]" in anonymized
    assert "student@example.com" not in anonymized
    assert "123-45-67" not in anonymized
    assert "4618" not in anonymized


def test_interviewer_prompt_anonymizes_survey_question() -> None:
    provider = RecordingFakeProvider()
    question = "Свяжитесь с нами по student@example.com, группа 4618?"

    asyncio.run(formulate_question(provider, question))

    prompt = "\n".join(message["content"] for message in provider.messages)
    assert "student@example.com" not in prompt
    assert "4618" not in prompt
    assert "[EMAIL]" in prompt
    assert "[ГРУППА]" in prompt


def test_crisis_phrase_detection() -> None:
    assert contains_crisis_phrase("Мне очень тяжело, не хочу больше жить.")
    assert contains_crisis_phrase("В ответе упомянуто самоубийство.")
    assert not contains_crisis_phrase("Хочу больше гулять и заниматься.")

"""Проверки на искусственных интервью, без сети GigaChat и рабочих БД."""

import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import pytest
from gigachat.exceptions import RateLimitError, ServerError
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.orm import Session

from app.config import Settings
from app.llm.gigachat import GigaChatProvider
from app.llm.queue import LocalQueue, QueueBusyError, RedisQueue, background_calls, slot
from app.main import create_app
from app.models import Survey


@asynccontextmanager
async def queues(distributed):
    if not distributed:
        local = LocalQueue()
        yield local, local, None
        return
    url = os.getenv("TEST_REDIS_URL")
    if not url:
        pytest.skip("Для проверки двух клиентов нужен отдельный TEST_REDIS_URL")
    prefix = f"test:{uuid4().hex}"
    async with Redis.from_url(url) as first, Redis.from_url(url) as second:
        api, worker = RedisQueue(first, prefix), RedisQueue(second, prefix)
        try:
            yield api, worker, first
        finally:
            await first.delete(*api.keys)


@pytest.mark.parametrize("distributed", [False, True])
def test_order_capacity_cancellation_and_fairness(distributed, monkeypatch):
    monkeypatch.setattr("app.llm.queue.CAPACITY", 8)
    monkeypatch.setattr("app.llm.queue.POLL_SECONDS", 0.01)

    async def scenario():
        order = []
        active = 0

        async def submit(queue, name):
            nonlocal active
            async with slot(queue):
                active += 1
                assert active == 1
                order.append(name)
                await asyncio.sleep(0.01)
                active -= 1

        async with queues(distributed) as (api, worker, redis):

            async def enqueue(queue, name, size):
                task = asyncio.create_task(submit(queue, name))
                while True:
                    await asyncio.sleep(0)
                    count = (
                        (await redis.zcard(api.keys[2]))
                        if redis
                        else len(api.live) + len(api.batch)
                    )
                    if count == size:
                        return task

            async with slot(api):
                async with background_calls():
                    job = await enqueue(worker, "report", 1)
                cancelled = await enqueue(api, "cancel", 2)
                live = [await enqueue(api, i, 3 + i) for i in range(6)]
                with pytest.raises(QueueBusyError):
                    await submit(api, "extra")
                cancelled.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await cancelled
                assert not order
            await asyncio.gather(job, *live)
            assert order == [0, 1, 2, 3, 4, "report", 5]
            if redis:
                assert not await redis.exists(*api.keys[:3], api.keys[-1])

    async def run():
        async with asyncio.timeout(10):
            await scenario()

    asyncio.run(run())


@pytest.mark.parametrize("distributed", [False, True])
def test_cancel_active_call_releases_next(distributed):
    async def run():
        entered = asyncio.Event()
        async with queues(distributed) as (api, worker, _):

            async def block():
                async with slot(worker):
                    entered.set()
                    await asyncio.Event().wait()

            task = asyncio.create_task(block())
            await entered.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            async with slot(api):
                pass

    asyncio.run(asyncio.wait_for(run(), 5))


def test_redis_stale_waiter_and_late_release():
    async def run():
        async with queues(True) as (api, worker, redis):
            live, _, expiry, _, owner = api.keys
            await redis.rpush(live, "gone")
            await redis.zadd(expiry, {"gone": 1})
            async with asyncio.timeout(2), slot(worker):
                await api.release("previous-owner", False, 1)
                assert await redis.exists(owner)
                assert not await redis.exists(live, expiry)
            assert not await redis.exists(owner)

    asyncio.run(run())


@pytest.mark.parametrize("distributed", [False, True])
@pytest.mark.parametrize(("error", "status"), [(RateLimitError, 429), (ServerError, 503)])
def test_retry_after_pauses_every_client_and_retries_last(distributed, error, status, monkeypatch):
    monkeypatch.setattr("app.llm.gigachat.RATE_LIMIT_RETRY_DELAY_SECONDS", 0)
    monkeypatch.setattr("app.llm.queue.POLL_SECONDS", 0.01)

    async def run():
        calls = []
        entered = asyncio.Event()
        resume = asyncio.Event()

        async def request(messages):
            calls.append((messages[0]["content"], time.monotonic()))
            if len(calls) == 1:
                entered.set()
                await resume.wait()
                raise error("test", status, b"", httpx.Headers({"Retry-After": "0.15"}))
            return "OK"

        async with queues(distributed) as (api, worker, redis):
            a, b = [GigaChatProvider(Settings(gigachat_credentials="test")) for _ in range(2)]
            if distributed:
                a._queue, b._queue = api, worker
            a._request = b._request = request
            first = asyncio.create_task(a.get_response([{"role": "user", "content": "one"}]))
            await entered.wait()
            second = asyncio.create_task(b.get_response([{"role": "user", "content": "two"}]))
            while not (await redis.llen(api.keys[0]) if redis else a._queue.live):
                await asyncio.sleep(0.001)
            started = time.monotonic()
            resume.set()
            assert await asyncio.gather(first, second) == ["OK", "OK"]
            assert [name for name, _ in calls] == ["one", "two", "one"]
            assert calls[1][1] - started >= 0.14

    asyncio.run(asyncio.wait_for(run(), 5))


def test_redis_down_does_not_bypass_queue():
    class Down:
        async def acquire(self, *args):
            raise RedisConnectionError

        async def release(self, *args):
            raise RedisConnectionError

    async def run():
        async with slot(Down()):
            pytest.fail("Запрос к модели при потере общей очереди")

    with pytest.raises(QueueBusyError):
        asyncio.run(run())


def test_deadline_expires_without_charging_attempt(monkeypatch, caplog):
    caplog.set_level("INFO", logger="uvicorn.error")
    monkeypatch.setattr("app.llm.gigachat.INTERACTIVE_TIMEOUT", 0.05)
    provider = GigaChatProvider(Settings(gigachat_credentials="test"))
    provider._queue = LocalQueue()

    async def blocked(messages):
        pytest.fail("Не должно быть запроса к модели")

    provider._request = blocked

    async def run():
        async with slot(provider._queue):
            with pytest.raises(QueueBusyError):
                await provider.get_response([])
            assert not provider._queue.live
        assert provider._queue.owner is None

    asyncio.run(run())
    assert "api_ms=0" in caplog.text and "admitted=False" in caplog.text


def test_parallel_interviews_and_retry(tmp_path, monkeypatch):
    provider = GigaChatProvider(Settings(gigachat_credentials="test"))
    app = create_app(database_url=f"sqlite:///{tmp_path / 'chat.db'}", llm_provider=provider)
    calls = 0
    active = 0
    peak = 0

    async def request(messages):
        nonlocal calls, active, peak
        calls += 1
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0.02)
        active -= 1
        if calls == 1:
            return "Что понравилось?"
        return json.dumps(
            dict(
                answer_type="clear",
                action="next",
                question=None,
                covered_topics=[],
                reason_code="sufficient",
            )
        )

    provider._request = request

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=transport, base_url="http://test") as client,
        ):
            with Session(app.state.database_engine) as db:
                db.add(
                    Survey(
                        title="Тест", goal="Оценка", questions=["Что понравилось?", "Что улучшить?"]
                    )
                )
                db.commit()

            starts = await asyncio.gather(
                *(client.post("/api/surveys/1/sessions") for _ in range(8))
            )
            assert all(s.status_code == 201 for s in starts)
            ids = [s.json()["session_id"] for s in starts]
            assert len(set(ids)) == 8
            assert calls == 1

            async def send(sid, retry=False):
                form = {"client_message_id": f"step-{sid}", "version": 0}
                if not retry:
                    form["content"] = f"Практическое занятие {sid}"
                return await client.post(f"/api/sessions/{sid}/messages", json=form)

            with monkeypatch.context() as patch:
                patch.setattr("app.llm.queue.CAPACITY", 0)
                busy = await send(ids[0])
                assert busy.status_code == 503
                assert busy.headers["Retry-After"] == "5"
            replies = await asyncio.gather(send(ids[0], True), *(send(sid) for sid in ids))
            assert all(r.status_code == 200 and r.json()["version"] == 1 for r in replies)
            assert calls == 9
            assert peak == 1
            for sid in ids:
                history = (await client.get(f"/api/sessions/{sid}")).json()
                assert history["pending"] is None
                assert len(history["messages"]) == 3
                assert history["messages"][1]["content"] == f"Практическое занятие {sid}"
                assert history["messages"][-1]["content"] == "Что улучшить?"
            with Session(app.state.database_engine) as db:
                db.get(Survey, 1).questions = ["Что изменить?", "Как это сделать?"]
                db.commit()
            restarted = await client.post("/api/surveys/1/sessions")
            assert restarted.json()["message"] == "Что изменить?"
            assert calls == 10

    asyncio.run(asyncio.wait_for(run(), 15))

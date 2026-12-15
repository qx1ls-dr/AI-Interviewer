"""Один вызов на ключ GigaChat. Очередь хранит только случайные номера заявок."""

import asyncio
import hashlib
import logging
import time
from collections import deque
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import uuid4
from weakref import WeakValueDictionary

from redis.exceptions import RedisError

logger = logging.getLogger("uvicorn.error")
CAPACITY = 64
BURST = 5
POLL_SECONDS = 0.1
background = ContextVar("llm_background", default=False)


class QueueBusyError(RuntimeError):
    """Модель занята или общая очередь недоступна."""


@asynccontextmanager
async def background_calls():
    token = background.set(True)
    try:
        yield
    finally:
        background.reset(token)


class LocalQueue:
    """Для одного процесса API без Redis."""

    def __init__(self):
        self.live = deque()
        self.batch = deque()
        self.owner = None
        self.streak = 0
        self.resume_at = 0.0
        self.changed = asyncio.Event()

    async def acquire(self, ticket, batch):
        if len(self.live) + len(self.batch) >= CAPACITY:
            raise QueueBusyError
        lane = self.batch if batch else self.live
        lane.append(ticket)
        while True:
            self.changed.clear()
            delay = self.resume_at - time.monotonic()
            if not self.owner and delay <= 0:
                use_batch = self.batch and (not self.live or self.streak >= BURST)
                first = self.batch if use_batch else self.live
                if first[0] == ticket:
                    self.owner = first.popleft()
                    self.streak = self.streak + 1 if self.batch and not batch else 0
                    return
            try:
                await asyncio.wait_for(self.changed.wait(), delay if delay > 0 else None)
            except TimeoutError:
                continue

    async def release(self, ticket, batch, cooldown):
        if self.owner == ticket:
            self.owner = None
            self.resume_at = time.monotonic() + cooldown
        else:
            lane = self.batch if batch else self.live
            if ticket in lane:
                lane.remove(ticket)
        self.changed.set()


_local_queues = WeakValueDictionary()


def local_queue(credentials: str) -> LocalQueue:
    # Клиенты чата и векторизации с одним ключом делят очередь в цикле API.
    key = asyncio.get_running_loop(), hashlib.sha256(credentials.encode()).digest()
    return _local_queues.setdefault(key, LocalQueue())


# Redis выполняет каждую проверку и выдачу права на вызов атомарно.
# Метки ожидания обновляются при опросе. После гибели процесса они исчезнут
# за 5 с, а занятый слот за 65 с (таймаут самого вызова 20 с).
_ACQUIRE = """
local live, batch, expiry, streak, slot = unpack(KEYS)
local ticket, lane = ARGV[1], KEYS[tonumber(ARGV[2])]
local capacity, burst = tonumber(ARGV[3]), tonumber(ARGV[4])
local clock = redis.call('TIME')
local now = clock[1] * 1000 + math.floor(clock[2] / 1000)
for _, dead in ipairs(redis.call('ZRANGEBYSCORE', expiry, '-inf', now)) do
    redis.call('LREM', live, 1, dead)
    redis.call('LREM', batch, 1, dead)
    redis.call('ZREM', expiry, dead)
end
if not redis.call('ZSCORE', expiry, ticket) then
    if redis.call('ZCARD', expiry) >= capacity then return -1 end
    redis.call('RPUSH', lane, ticket)
end
redis.call('ZADD', expiry, now + 5000, ticket)
redis.call('EXPIRE', expiry, 70)
redis.call('EXPIRE', lane, 70)
if redis.call('EXISTS', slot) == 1 then return 0 end
local waiting = redis.call('LLEN', batch) > 0
local count = tonumber(redis.call('GET', streak) or '0')
local next_lane = live
if waiting and (redis.call('LLEN', live) == 0 or count >= burst) then next_lane = batch end
if redis.call('LINDEX', next_lane, 0) ~= ticket then return 0 end
redis.call('SET', slot, ticket, 'EX', 65)
redis.call('LPOP', lane)
redis.call('ZREM', expiry, ticket)
redis.call('SET', streak, waiting and lane == live and count + 1 or 0, 'EX', 70)
return 1
"""

_RELEASE = """
local live, batch, expiry, streak, slot = unpack(KEYS)
local ticket, pause = ARGV[1], tonumber(ARGV[2])
redis.call('LREM', KEYS[tonumber(ARGV[3])], 1, ticket)
redis.call('ZREM', expiry, ticket)
if redis.call('GET', slot) == ticket then
    if pause > 0 then redis.call('SET', slot, 'cooldown', 'PX', pause)
    else redis.call('DEL', slot) end
end
return 1
"""


class RedisQueue:
    """Общая очередь API, RQ и поиска тем на одном Redis."""

    def __init__(self, redis, prefix="gigachat"):
        self.keys = [f"{prefix}:{key}" for key in ("live", "batch", "expiry", "streak", "slot")]
        self.claim = redis.register_script(_ACQUIRE)
        self.free = redis.register_script(_RELEASE)

    async def acquire(self, ticket, batch):
        while True:
            result = await self.claim(
                keys=self.keys, args=[ticket, 2 if batch else 1, CAPACITY, BURST]
            )
            if result == 1:
                return
            if result < 0:
                raise QueueBusyError
            await asyncio.sleep(POLL_SECONDS)

    async def release(self, ticket, batch, cooldown):
        await self.free(keys=self.keys, args=[ticket, int(cooldown * 1000), 2 if batch else 1])


@dataclass
class Lease:
    cooldown: float = 0


@asynccontextmanager
async def slot(queue, started=None):
    queued = time.monotonic()
    acquired = False
    lease = Lease()
    ticket = uuid4().hex
    batch = background.get()
    try:
        try:
            await queue.acquire(ticket, batch)
        except RedisError:
            raise QueueBusyError from None
        acquired = True
        yield lease
    finally:
        if not acquired:
            end = time.monotonic()
            logger.info(
                "gigachat background=%s queue_ms=%d api_ms=0 total_ms=%d error=True admitted=False",
                batch,
                (end - queued) * 1000,
                (end - (started or queued)) * 1000,
            )
        # При потере связи у слота и заявки есть срок жизни. Успешный ответ сохраняем.
        with suppress(RedisError):
            await queue.release(ticket, batch, lease.cooldown)

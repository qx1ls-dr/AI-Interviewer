"""Учётные записи сотрудников и отзывные сессии в отдельной БД."""

import hashlib
import re
import secrets
import time
from collections import deque
from datetime import UTC, datetime, timedelta
from functools import cache
from threading import BoundedSemaphore, Lock
from typing import Literal
from urllib.parse import urlsplit

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, SecretStr, StrictBool
from sqlalchemy import DateTime, ForeignKey, String, delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.config import Settings
from app.models import Base
from app.records import Event

_HASHER = PasswordHasher(type=Type.ID)
_HASH_SLOTS = BoundedSemaphore(2)
_SESSION_TTL = timedelta(hours=8)
_USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{2,63}")


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    role: Mapped[str] = mapped_column(String(16))
    password_hash: Mapped[str] = mapped_column(String(255))
    active: Mapped[bool] = mapped_column(default=True)
    version: Mapped[int] = mapped_column(default=1)


class UserSession(Base):
    __tablename__ = "user_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    user_version: Mapped[int]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


IDENTITY_TABLES = [User.__table__, UserSession.__table__]


class UserInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    role: Literal["admin", "organizer"]
    active: bool


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    username: str
    password: SecretStr


class OrganizerUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    password: SecretStr | None = None
    active: StrictBool | None = None


class _AccessRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                response = await handler(request)
            except RequestValidationError:
                # Стандартный ответ FastAPI включает исходные поля, в том числе пароль.
                raise HTTPException(422, "Проверьте данные учётной записи") from None
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle


router = APIRouter(route_class=_AccessRoute)


class _LoginAttempts:
    """Короткое окно на процесс. Не записываем IP в базы и журнал."""

    def __init__(self) -> None:
        self.recent: deque[tuple[float, str, str]] = deque(maxlen=4096)
        self.lock = Lock()

    def check(self, source: str, username: str) -> None:
        with self.lock:
            now = time.monotonic()
            while self.recent and self.recent[0][0] <= now - 60:
                self.recent.popleft()
            if (
                sum(ip == source for _, ip, _ in self.recent) >= 30
                or sum(name == username for _, _, name in self.recent) >= 10
            ):
                raise HTTPException(429, "Повторите вход позже", headers={"Retry-After": "60"})
            self.recent.append((now, source, username))


def _hash_password(password: str) -> str:
    if not 12 <= len(password) <= 128 or not password.strip():
        raise HTTPException(422, "Длина пароля должна быть от 12 до 128 символов")
    with _HASH_SLOTS:
        return _HASHER.hash(password)


@cache
def _dummy_hash() -> str:
    return _hash_password(secrets.token_urlsafe(32))


def _matches(password_hash: str, password: str) -> bool:
    try:
        with _HASH_SLOTS:
            return _HASHER.verify(password_hash, password)
    except (InvalidHashError, VerificationError):
        return False


def _revoke(database: Session, user: User) -> None:
    # Версия также закрывает гонку с незавершённым входом по прежнему паролю.
    user.version += 1
    database.execute(delete(UserSession).where(UserSession.user_id == user.id))


def bootstrap_access(app: FastAPI, settings: Settings) -> None:
    production = settings.app_env in {"pilot", "production"}
    origin = settings.public_origin.strip().removesuffix("/")
    if origin or production:
        url = urlsplit(origin)
        if (
            url.scheme not in ({"https"} if production else {"https", "http"})
            or not url.hostname
            or url.username is not None
            or url.path
            or url.query
            or url.fragment
            or any(char.isspace() for char in origin)
        ):
            raise RuntimeError("Укажите PUBLIC_ORIGIN сайта без пути, в пилоте обязателен HTTPS")

    password = settings.admin_password.get_secret_value()
    username = settings.admin_username.strip()
    if production and not password:
        raise RuntimeError("Для пилота требуется ADMIN_PASSWORD")
    if password and (
        not _USERNAME.fullmatch(username) or not 12 <= len(password) <= 128 or not password.strip()
    ):
        raise RuntimeError("Проверьте ADMIN_USERNAME и длину ADMIN_PASSWORD (12–128 символов)")

    state = app.state
    state.public_origin = origin
    state.strict_origin = production
    state.secure_cookie = production or origin.startswith("https://")
    state.session_cookie = "__Host-interviewer" if state.secure_cookie else "interviewer"
    state.login_attempts = _LoginAttempts()
    Base.metadata.create_all(state.identity_engine, tables=[*IDENTITY_TABLES, Event.__table__])
    with Session(state.identity_engine) as database:
        admin = database.scalar(select(User).where(User.role == "admin"))
        state.auth_required = bool(password) or admin is not None
        if not password:
            return
        username = username.lower()
        if admin is None:
            database.add(
                User(username=username, password_hash=_hash_password(password), role="admin")
            )
            database.add(Event(actor=0, action="admin_created", survey_id=0))
        elif admin.username != username:
            raise RuntimeError("ADMIN_USERNAME не совпадает с существующей учётной записью")
        elif not _matches(admin.password_hash, password):
            admin.password_hash = _hash_password(password)
            _revoke(database, admin)
            database.add(Event(actor=0, action="admin_password_reset", survey_id=0))
        database.commit()
        _dummy_hash()


def check_origin(request: Request) -> None:
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    state = request.app.state
    origins = request.headers.getlist("origin")
    expected = state.public_origin or f"{request.url.scheme}://{request.url.netloc}"
    if (origins or state.strict_origin) and origins != [expected]:
        raise HTTPException(403, "Источник запроса не разрешён")


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _cookie_hash(request: Request) -> str:
    return _digest(request.cookies.get(request.app.state.session_cookie, ""))


def require_user(request: Request) -> UserInfo:
    check_origin(request)
    with Session(request.app.state.identity_engine) as database:
        user = database.scalar(
            select(User)
            .join(UserSession)
            .where(
                UserSession.token_hash == _cookie_hash(request),
                UserSession.expires_at > datetime.now(UTC),
                UserSession.user_version == User.version,
                User.active.is_(True),
            )
        )
        if user is None:
            raise HTTPException(401, "Требуется вход")
        return UserInfo.model_validate(user)


def require_admin(request: Request) -> UserInfo:
    user = require_user(request)
    if user.role != "admin":
        raise HTTPException(403, "Требуются права администратора")
    return user


@router.post("/auth/login")
def login(request: Request, response: Response, credentials: Credentials) -> UserInfo:
    check_origin(request)
    state = request.app.state
    username = credentials.username.strip()
    password = credentials.password.get_secret_value()
    denied = HTTPException(401, "Неверный логин или пароль")
    if not _USERNAME.fullmatch(username) or len(password) > 128:
        raise denied
    username = username.lower()
    state.login_attempts.check(request.client.host if request.client else "", username)
    with Session(state.identity_engine, expire_on_commit=False) as database:
        user = database.scalar(select(User).where(User.username == username))
        valid = _matches(user.password_hash if user else _dummy_hash(), password)
        if not valid or user is None or not user.active:
            database.add(Event(actor=0, action="login_failed", survey_id=0))
            database.commit()
            raise denied
        now = datetime.now(UTC)
        database.execute(
            delete(UserSession).where(
                (UserSession.token_hash == _cookie_hash(request)) | (UserSession.expires_at <= now)
            )
        )
        token = secrets.token_urlsafe(32)
        database.add(
            UserSession(
                token_hash=_digest(token),
                user_id=user.id,
                user_version=user.version,
                expires_at=now + _SESSION_TTL,
            )
        )
        database.add(Event(actor=user.id, action="login", survey_id=0))
        database.commit()
        response.set_cookie(
            state.session_cookie,
            token,
            max_age=int(_SESSION_TTL.total_seconds()),
            secure=state.secure_cookie,
            httponly=True,
            samesite="strict",
        )
        return UserInfo.model_validate(user)


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response) -> None:
    check_origin(request)
    state = request.app.state
    with Session(state.identity_engine) as database:
        session = database.get(UserSession, _cookie_hash(request))
        if session is not None:
            database.add(Event(actor=session.user_id, action="logout", survey_id=0))
            database.delete(session)
        database.commit()
    response.delete_cookie(
        state.session_cookie, secure=state.secure_cookie, httponly=True, samesite="strict"
    )


@router.get("/auth/me")
def current_user(request: Request) -> UserInfo:
    return require_user(request)


@router.get("/admin/users")
def list_users(request: Request) -> list[UserInfo]:
    require_admin(request)
    with Session(request.app.state.identity_engine) as database:
        return [
            UserInfo.model_validate(user)
            for user in database.scalars(select(User).order_by(User.id))
        ]


@router.post("/admin/users", status_code=201)
def create_organizer(request: Request, credentials: Credentials) -> UserInfo:
    admin = require_admin(request)
    username = credentials.username.strip()
    if not _USERNAME.fullmatch(username):
        raise HTTPException(422, "Логин должен содержать 3–64 символа: латиницу, цифры, . _ -")
    user = User(
        username=username.lower(),
        role="organizer",
        password_hash=_hash_password(credentials.password.get_secret_value()),
    )
    with Session(request.app.state.identity_engine, expire_on_commit=False) as database:
        database.add(user)
        database.add(Event(actor=admin.id, action="organizer_created", survey_id=0))
        try:
            database.commit()
        except IntegrityError:
            raise HTTPException(409, "Логин уже занят") from None
        return UserInfo.model_validate(user)


@router.patch("/admin/users/{user_id}")
def update_organizer(request: Request, user_id: int, changes: OrganizerUpdate) -> UserInfo:
    admin = require_admin(request)
    if changes.password is None and changes.active is None:
        raise HTTPException(422, "Укажите новый пароль или статус учётной записи")
    with Session(request.app.state.identity_engine, expire_on_commit=False) as database:
        user = database.get(User, user_id, with_for_update=True)
        if user is None or user.role != "organizer":
            raise HTTPException(404, "Организатор не найден")
        if changes.password is not None:
            user.password_hash = _hash_password(changes.password.get_secret_value())
            database.add(Event(actor=admin.id, action="organizer_password_reset", survey_id=0))
        if changes.active is not None:
            user.active = changes.active
            action = "organizer_enabled" if user.active else "organizer_disabled"
            database.add(Event(actor=admin.id, action=action, survey_id=0))
        _revoke(database, user)
        database.commit()
        return UserInfo.model_validate(user)

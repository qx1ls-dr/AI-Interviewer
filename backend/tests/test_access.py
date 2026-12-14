import hashlib
import secrets
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app.access import User, UserSession, bootstrap_access, router
from app.config import Settings
from app.database import create_database_engine, create_tables
from app.records import Event

ORIGIN = "https://portal.example.org"
LOGIN = "/api/auth/login"
LOGOUT = "/api/auth/logout"
ME = "/api/auth/me"
USERS = "/api/admin/users"


@pytest.fixture
def application():
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.state.identity_engine = create_database_engine("sqlite://")
    try:
        yield app
    finally:
        app.state.identity_engine.dispose()


@pytest.fixture
def admin():
    return {"username": "admin", "password": secrets.token_urlsafe(24)}


@pytest.fixture
def client(application, admin):
    settings = Settings.model_construct(
        app_env="pilot", public_origin=ORIGIN, admin_password=SecretStr(admin["password"])
    )
    bootstrap_access(application, settings)
    with TestClient(application, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        yield client


def test_sessions_are_revocable_and_store_only_hashes(application, client, admin):
    assert client.get(ME).status_code == 401
    assert client.get(USERS).status_code == 401
    login = client.post(LOGIN, json=admin)
    assert login.status_code == 200
    assert login.json() == {"id": 1, "username": "admin", "role": "admin", "active": True}
    assert login.headers["cache-control"] == "no-store"
    cookie = login.headers["set-cookie"].lower()
    for constraint in ("httponly", "samesite=strict", "secure", "max-age=28800", "path=/"):
        assert constraint in cookie
    assert "domain=" not in cookie
    name = "__Host-interviewer"
    token = login.cookies[name]
    with Session(application.state.identity_engine) as database:
        user = database.scalar(select(User))
        assert user.password_hash.startswith("$argon2id$")
        assert admin["password"] not in user.password_hash
        session = database.scalar(select(UserSession))
        assert session.token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert client.get(ME).json() == login.json()
    assert client.post(LOGOUT).status_code == 204
    assert name not in client.cookies
    with Session(application.state.identity_engine) as database:
        events = database.scalars(select(Event).order_by(Event.id))
        assert [(event.action, event.actor) for event in events] == [
            ("admin_created", 0),
            ("login", 1),
            ("logout", 1),
        ]
    client.cookies.set(name, token)
    assert client.get(ME).status_code == 401


def test_rotation_expiry_and_restarting_without_password(application, client, admin):
    first = client.post(LOGIN, json=admin)
    assert first.status_code == 200
    with Session(application.state.identity_engine) as database:
        database.scalar(select(UserSession)).expires_at = datetime.now(UTC) - timedelta(hours=1)
        database.commit()
    assert client.get(ME).status_code == 401
    assert client.post(LOGIN, json=admin).status_code == 200
    cfg = Settings.model_construct(
        app_env="pilot", public_origin=ORIGIN, admin_password=SecretStr(secrets.token_urlsafe(24))
    )
    bootstrap_access(application, cfg)
    assert client.get(ME).status_code == 401
    assert client.post(LOGIN, json=admin).status_code == 401
    updated = {**admin, "password": cfg.admin_password.get_secret_value()}
    assert client.post(LOGIN, json=updated).status_code == 200
    bootstrap_access(application, cfg)
    assert client.get(ME).status_code == 200
    bootstrap_access(application, Settings.model_construct())
    assert application.state.auth_required is True


def test_organizer_management_and_revocation(application, client, admin):
    assert client.post(LOGIN, json=admin).status_code == 200
    organizer = {"username": "Editor-1", "password": secrets.token_urlsafe(24)}
    assert client.post(USERS, json={**organizer, "role": "admin"}).status_code == 422
    assert client.post(USERS, json={**organizer, "password": "x"}).status_code == 422
    created = client.post(USERS, json=organizer)
    assert created.status_code == 201
    assert created.json()["role"] == "organizer"
    assert created.json()["username"] == "editor-1"
    assert client.post(USERS, json={**organizer, "username": "editor-1"}).status_code == 409
    listed = client.get(USERS)
    assert len(listed.json()) == 2
    assert "password" not in listed.text
    assert client.patch(f"{USERS}/1", json={"active": False}).status_code == 404
    account = f"{USERS}/{created.json()['id']}"
    assert client.patch(account, json={"role": "admin"}).status_code == 422
    with (
        TestClient(application, base_url=ORIGIN, headers={"origin": ORIGIN}) as first,
        TestClient(application, base_url=ORIGIN, headers={"origin": ORIGIN}) as second,
    ):
        for browser in (first, second):
            assert browser.post(LOGIN, json=organizer).status_code == 200
            assert browser.get(USERS).status_code == 403
            assert browser.post(USERS, json=admin).status_code == 403
            assert browser.patch(account, json={"active": False}).status_code == 403
        password = secrets.token_urlsafe(24)
        assert client.patch(account, json={"password": password}).status_code == 200
        assert first.get(ME).status_code == second.get(ME).status_code == 401
        assert first.post(LOGIN, json=organizer).status_code == 401
        organizer["password"] = password
        assert first.post(LOGIN, json=organizer).status_code == 200
        assert client.patch(account, json={"active": False}).json()["active"] is False
        assert first.get(ME).status_code == 401
        assert first.post(LOGIN, json=organizer).status_code == 401
        assert client.patch(account, json={"active": True}).status_code == 200
        assert first.get(ME).status_code == 401
        assert first.post(LOGIN, json=organizer).status_code == 200
    with Session(application.state.identity_engine) as database:
        actions = set(database.scalars(select(Event.action)))
        assert {
            "organizer_created",
            "organizer_password_reset",
            "organizer_disabled",
            "organizer_enabled",
            "login_failed",
        } <= actions


def test_cross_origin_and_validation_errors(client, admin):
    del client.headers["origin"]
    assert client.post(LOGIN, json=admin).status_code == 403
    for origin in ("null", ORIGIN + ".invalid", "http://portal.example.org"):
        assert client.post(LOGIN, headers={"origin": origin}, json=admin).status_code == 403
    client.headers["origin"] = ORIGIN
    malformed = client.post(LOGIN, json={"password": admin["password"]})
    assert malformed.status_code == 422
    assert admin["password"] not in malformed.text
    assert client.post(LOGIN, json=admin).status_code == 200
    assert client.post(LOGOUT, headers={"origin": "null"}).status_code == 403
    assert client.get(ME).status_code == 200


def test_failed_logins_are_generic_and_limited(client, admin):
    invalid = {**admin, "password": secrets.token_urlsafe(24)}
    unknown = client.post(LOGIN, json={**invalid, "username": "missing"})
    assert unknown.status_code == 401
    for _ in range(10):
        wrong = client.post(LOGIN, json=invalid)
        assert wrong.status_code == 401
        assert wrong.json() == unknown.json()
    assert client.post(LOGIN, json=invalid).status_code == 429


def test_bootstrap_for_empty_install_and_separate_stores(application, admin):
    bootstrap_access(application, Settings.model_construct())
    assert application.state.auth_required is False
    identity = inspect(application.state.identity_engine).get_table_names()
    assert {"users", "user_sessions"} <= set(identity)
    assert not {"surveys", "sessions", "messages"} & set(identity)
    analytics = create_database_engine("sqlite://")
    try:
        create_tables(analytics)
        tables = inspect(analytics).get_table_names()
        assert not {"users", "user_sessions"} & set(tables)
    finally:
        analytics.dispose()
    for origin in ("", "http://portal.example.org", ORIGIN + "/path"):
        settings = Settings.model_construct(
            app_env="pilot", public_origin=origin, admin_password=SecretStr(admin["password"])
        )
        with pytest.raises(RuntimeError, match="PUBLIC_ORIGIN"):
            bootstrap_access(application, settings)
    cfg = Settings.model_construct(app_env="production", public_origin=ORIGIN)
    with pytest.raises(RuntimeError, match="ADMIN_PASSWORD"):
        bootstrap_access(application, cfg)

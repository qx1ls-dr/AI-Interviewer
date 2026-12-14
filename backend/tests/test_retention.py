from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import create_database_engine, create_tables
from app.models import Base, InterviewSession, Message, Survey
from app.records import PRIVATE_TABLES, Invite, Original, Participation, Plan, Turn, now
from app.retention import purge


def test_purge_keeps_recent_sessions_ongoing_analysis_and_aggregate():
    analytics = create_database_engine("sqlite://")
    identity = create_database_engine("sqlite://")
    create_tables(analytics)
    Base.metadata.create_all(identity, tables=PRIVATE_TABLES)
    with Session(analytics) as db, Session(identity) as private:
        for sid, state, age in [(1, "ready", 31), (2, "analyzing", 35), (3, "closed", 2)]:
            db.add(Survey(id=sid, title="Демо", goal="Тест"))
            db.add(Plan(survey_id=sid, state=state, report={"total": 5} if sid == 1 else None))
            db.add(InterviewSession(id=sid, survey_id=sid, created_at=now() - timedelta(days=age)))
            db.add(Participation(session_id=sid, status="confirmed"))
            db.add(Message(id=sid, session_id=sid, role="user", content="Пример"))
            db.add(Turn(session_id=sid, client_message_id="m", message_id=sid))
            private.add(Original(session_id=sid, client_message_id="m", content="Пример"))
            private.add(
                Invite(
                    id=sid,
                    survey_id=sid,
                    digest=str(sid),
                    session_id=sid,
                    browser=str(sid),
                    consent_at=now(),
                    consent_version="v1",
                )
            )
        db.commit()
        private.commit()
    with pytest.raises(ValueError):
        purge(analytics, identity, 0, apply=True)
    assert purge(analytics, identity, 30) == 1
    assert purge(analytics, identity, 30, apply=True) == 1
    assert purge(analytics, identity, 30, apply=True) == 0
    with Session(analytics) as db, Session(identity) as private:
        assert db.get(Plan, 1).report == {"total": 5}
        assert set(db.scalars(select(InterviewSession.id))) == {2, 3}
        for table in (Message, Participation, Turn):
            assert set(db.scalars(select(table.session_id))) == {2, 3}
        assert set(private.scalars(select(Original.session_id))) == {2, 3}
        token = private.get(Invite, 1)
        assert token.revoked and token.session_id is None and token.browser is None
        assert token.consent_version is None and token.consent_at is None
        assert not private.get(Invite, 2).revoked
    analytics.dispose()
    identity.dispose()

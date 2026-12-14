"""Плановая очистка исходных реплик и привязок после истечения срока хранения."""

import argparse
from datetime import timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import create_database_engine
from app.models import InterviewSession, Message
from app.records import Invite, Original, Participation, Plan, Turn, now


def purge(analytics, identity, days: int, apply: bool = False):
    if days < 1:
        raise ValueError("Срок хранения должен быть положительным")
    cutoff = now() - timedelta(days=days)
    with Session(analytics) as db, Session(identity) as private:
        # В процессе анализа нельзя менять набор данных. Завершённый агрегат сохраняется.
        ids = list(
            db.scalars(
                select(InterviewSession.id)
                .join(Plan, Plan.survey_id == InterviewSession.survey_id)
                .where(InterviewSession.created_at < cutoff, Plan.state != "analyzing")
                .with_for_update()
            )
        )
        if apply and ids:
            private.execute(delete(Original).where(Original.session_id.in_(ids)))
            private.execute(
                update(Invite)
                .where(Invite.session_id.in_(ids))
                .values(
                    revoked=True,
                    session_id=None,
                    browser=None,
                    consent_at=None,
                    consent_version=None,
                )
            )
            for table in (Turn, Participation, Message):
                db.execute(delete(table).where(table.session_id.in_(ids)))
            db.execute(delete(InterviewSession).where(InterviewSession.id.in_(ids)))
            private.commit()
            db.commit()
        return len(ids)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    settings = get_settings()
    if (
        not settings.retention_days
        or not settings.identity_database_url
        or not settings.analytics_database_url
    ):
        raise SystemExit("Задайте срок хранения RETENTION_DAYS и адреса двух баз")
    count = purge(
        create_database_engine(settings.analytics_database_url),
        create_database_engine(settings.identity_database_url),
        settings.retention_days,
        args.apply,
    )
    print("Удалено интервью" if args.apply else "К удалению", count)


if __name__ == "__main__":
    main()

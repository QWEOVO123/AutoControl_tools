"""Durable reminders and their notification inbox."""

import asyncio
import logging
import time

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError

from ...redaction import redact_secrets
from ..models import Reminder

logger = logging.getLogger(__name__)


def reminder_output(item: Reminder) -> dict:
    return {
        "id": item.id, "message": item.message, "due_at": item.due_at,
        "notified_at": item.notified_at, "read": item.read_at is not None,
    }


class ReminderService:
    def __init__(self, database, realtime):
        self.database = database
        self.realtime = realtime
        self.delivery_lock = asyncio.Lock()

    def create(self, user_id: str, message: str, due_at: float, *, notify_now=False):
        with self.database.session() as db:
            item = Reminder(
                user_id=user_id, message=redact_secrets(message), due_at=due_at,
                notified_at=due_at if notify_now else None,
            )
            db.add(item)
            db.flush()
            return reminder_output(item)

    async def notify(self, user_id: str, message: str):
        async with self.delivery_lock:
            notification = await asyncio.to_thread(self.create, user_id, message, time.time(), notify_now=True)
            self._publish(user_id, notification)
            return notification

    def _publish(self, user_id, notification):
        self.realtime.publish(user_id, {"type": "notification.created", "notification": notification})

    def pending(self, user_id: str):
        statement = select(Reminder).where(
            Reminder.user_id == user_id, Reminder.notified_at.is_(None), Reminder.cancelled_at.is_(None),
        ).order_by(Reminder.due_at).limit(100)
        with self.database.session() as db:
            return [reminder_output(item) for item in db.scalars(statement)]

    def cancel(self, user_id: str, item_id: str) -> bool:
        with self.database.session() as db:
            result = db.execute(update(Reminder).where(
                Reminder.user_id == user_id, Reminder.id == item_id,
                Reminder.notified_at.is_(None), Reminder.cancelled_at.is_(None),
            ).values(cancelled_at=time.time()))
            return result.rowcount == 1

    def notifications(self, user_id: str):
        with self.database.session() as db:
            rows = db.scalars(select(Reminder).where(
                *self._visible(user_id),
            ).order_by(Reminder.notified_at.desc(), Reminder.id).limit(200))
            return [reminder_output(item) for item in rows]

    @staticmethod
    def _visible(user_id: str):
        return Reminder.user_id == user_id, Reminder.notified_at.is_not(None), Reminder.cleared_at.is_(None)

    def update_notifications(self, user_id: str, *, clear: bool, item_id: str | None = None):
        column = Reminder.cleared_at if clear else Reminder.read_at
        statement = update(Reminder).where(*self._visible(user_id), column.is_(None))
        if item_id is not None:
            statement = statement.where(Reminder.id == item_id)
        with self.database.session() as db:
            result = db.execute(statement.values({column: time.time()}))
            return result.rowcount

    def claim_due(self, now: float):
        due = select(Reminder.id).where(
            Reminder.due_at <= now, Reminder.notified_at.is_(None), Reminder.cancelled_at.is_(None),
        ).order_by(Reminder.due_at, Reminder.id).limit(100)
        with self.database.session() as db:
            rows = db.scalars(update(Reminder).where(
                Reminder.id.in_(due), Reminder.notified_at.is_(None), Reminder.cancelled_at.is_(None),
            ).values(notified_at=now).returning(Reminder))
            return [(item.user_id, reminder_output(item)) for item in rows]

    async def run(self):
        while True:
            try:
                async with self.delivery_lock:
                    for user_id, notification in await asyncio.to_thread(self.claim_due, time.time()):
                        self._publish(user_id, notification)
            except SQLAlchemyError:
                logger.exception("Reminder delivery failed; retrying on the next pass")
            await asyncio.sleep(1)

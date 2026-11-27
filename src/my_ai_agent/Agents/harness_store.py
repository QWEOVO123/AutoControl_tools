"""SQLite state for Harness tools, scoped to a user conversation or CLI session."""

import json
from threading import RLock
import time
from uuid import uuid4

from sqlalchemy import select

from ..web.models import HarnessRecord


def thread_key(runtime):
    key = runtime.config.get("configurable", {}).get("thread_id")
    if not isinstance(key, str) or not key:
        raise ValueError("需要有效的 Agent 会话。")
    return key


def root_key(key):
    return key.split(":agent-", 1)[0]


class HarnessStore:
    def __init__(self, database, *, web):
        self.database = database
        self.web = web
        self.lock = RLock()

    def conversation(self, thread):
        return root_key(thread).split(":", 1)[1] if self.web else None

    def read(self, thread, kind, item="current"):
        with self.database.session() as session:
            row = session.get(HarnessRecord, (thread, kind, item))
            return json.loads(row.data) if row is not None else None

    def list(self, thread, kind, limit=100):
        with self.database.session() as session:
            query = select(HarnessRecord).where(
                HarnessRecord.thread_id == thread, HarnessRecord.kind == kind,
            ).order_by(HarnessRecord.updated_at.desc()).limit(limit)
            return [json.loads(row.data) for row in session.scalars(query)]

    def update(self, thread, kind, item, transform):
        with self.lock, self.database.session() as session:
            row = session.get(HarnessRecord, (thread, kind, item))
            value = transform(json.loads(row.data) if row is not None else None)
            if value is None:
                if row is not None:
                    session.delete(row)
                return None
            data = json.dumps(value, ensure_ascii=False, allow_nan=False)
            if row is None:
                session.add(HarnessRecord(
                    thread_id=thread, kind=kind, id=item, conversation_id=self.conversation(thread), data=data,
                ))
            else:
                row.data = data
                row.updated_at = time.time()
            return value

    def put(self, thread, kind, value, item="current"):
        return self.update(thread, kind, item, lambda previous: value)

    def add(self, thread, kind, value):
        item = uuid4().hex
        return self.put(thread, kind, {"id": item, **value}, item)

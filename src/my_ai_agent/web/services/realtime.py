"""Account-scoped event fanout. HTTP snapshots repair gaps after reconnects."""

import asyncio
from dataclasses import dataclass, field


@dataclass(eq=False)
class Subscriber:
    session_hash: str
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=256))
    close_code: int = 1000

    def close(self, code: int):
        self.close_code = code
        while not self.queue.empty():
            self.queue.get_nowait()
        self.queue.put_nowait(None)


class RealtimeHub:
    def __init__(self):
        self.clients: dict[str, set[Subscriber]] = {}

    def connect(self, user_id: str, session_hash: str) -> Subscriber:
        client = Subscriber(session_hash)
        self.clients.setdefault(user_id, set()).add(client)
        return client

    def disconnect(self, user_id: str, client: Subscriber):
        clients = self.clients.get(user_id)
        if clients is not None:
            clients.discard(client)
            if not clients:
                self.clients.pop(user_id)

    def publish(self, user_id: str, event: dict):
        for client in tuple(self.clients.get(user_id, ())):
            try:
                client.queue.put_nowait(event)
            except asyncio.QueueFull:
                client.close(1013)
                self.disconnect(user_id, client)

    def revoke(self, user_id: str, session_hash: str | None = None):
        for client in tuple(self.clients.get(user_id, ())):
            if session_hash is None or client.session_hash == session_hash:
                client.close(4401)
                self.disconnect(user_id, client)

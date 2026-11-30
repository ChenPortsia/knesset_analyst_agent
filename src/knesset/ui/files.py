"""Element files in Postgres (`app.files`): Chainlit's storage client, so source panels, tables
and charts come back when a conversation is reopened, and a route that serves a file only to
the user who owns its thread."""

import asyncio
from typing import Any

from chainlit.data.storage_clients.base import BaseStorageClient

from knesset.ui.users import rows

PREFIX = "/files/"


class PostgresStorage(BaseStorageClient):
    async def upload_file(self, object_key: str, data: bytes | str,
                          mime: str = "application/octet-stream", overwrite: bool = True,
                          content_disposition: str | None = None) -> dict[str, Any]:  # fmt: skip
        body = data.encode() if isinstance(data, str) else data
        await asyncio.to_thread(rows, """
            insert into app.files (object_key, mime, data) values (%(k)s, %(m)s, %(d)s)
            on conflict (object_key) do update set mime = excluded.mime, data = excluded.data""",
            {"k": object_key, "m": mime, "d": body})  # fmt: skip
        return {"object_key": object_key, "url": await self.get_read_url(object_key)}

    async def delete_file(self, object_key: str) -> bool:
        await asyncio.to_thread(rows, "delete from app.files where object_key = %(k)s",
                                {"k": object_key})  # fmt: skip
        return True

    async def get_read_url(self, object_key: str) -> str:
        return PREFIX + object_key

    async def close(self) -> None:
        pass


def thread_of(object_key: str) -> str | None:
    """The thread a file belongs to (threads/<id>/files/<element>), or None."""
    parts = object_key.split("/")
    return parts[1] if len(parts) == 4 and parts[0] == "threads" and parts[2] == "files" else None


def read(object_key: str) -> tuple[bytes, str] | None:
    found = rows("select data, mime from app.files where object_key = %(k)s", {"k": object_key})
    return (bytes(found[0]["data"]), found[0]["mime"]) if found else None

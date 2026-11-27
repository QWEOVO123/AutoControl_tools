"""Workspace selection and atomic, ordered file mutations."""

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from hashlib import sha256
import os
from pathlib import Path
from stat import S_IMODE
from tempfile import NamedTemporaryFile
from threading import RLock

WORKSPACE: ContextVar[Path | None] = ContextVar("agent_workspace", default=None)
_locks = tuple(RLock() for _ in range(256))


def workspace_path(path: str | Path) -> Path:
    target = Path(path).expanduser()
    return ((WORKSPACE.get() or Path.cwd()) / target).resolve()


@contextmanager
def mutation_lock(*paths: Path):
    # A bounded stripe table avoids retaining a lock for every path ever seen.
    keys = sorted({hash(os.path.normcase(str(path.resolve()))) % len(_locks) for path in paths})
    with ExitStack() as stack:
        for key in keys:
            stack.enter_context(_locks[key])
        yield


def file_version(data: bytes) -> str:
    return sha256(data).hexdigest()


class StaleFileError(ValueError):
    code = "FS_STALE_VERSION"


def require_version(target: Path, expected: str | None, data: bytes | None) -> None:
    if expected is not None and (data is None or file_version(data) != expected):
        raise StaleFileError(f"{target} 已变化，请重新读取该文件再修改。")


def atomic_write(target: Path, data: bytes, *, overwrite: bool) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    existing_mode = S_IMODE(target.stat().st_mode) if overwrite and target.exists() else None
    with NamedTemporaryFile(dir=target.parent, prefix=".agent-write-", delete=False) as stream:
        staging = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            staging.unlink(missing_ok=True)
            raise
    try:
        if existing_mode is not None:
            staging.chmod(existing_mode)
        if overwrite:
            os.replace(staging, target)
        else:
            os.link(staging, target)
    finally:
        staging.unlink(missing_ok=True)

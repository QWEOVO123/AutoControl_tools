"""Persistent references to toolchains already installed on this host."""

from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3

from langchain.tools import tool

from ._common import tool_errors


CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS toolchains (
    name TEXT NOT NULL, version TEXT NOT NULL, executable TEXT NOT NULL,
    PRIMARY KEY (name, version)
)
"""


def registry_path():
    return Path.home() / ".agent" / "toolchains.sqlite3"


def installed_toolchains():
    registry = registry_path()
    if not registry.is_file():
        return []
    try:
        with closing(sqlite3.connect(registry, timeout=5)) as connection:
            rows = connection.execute("SELECT name, version, executable FROM toolchains ORDER BY name, version")
            return [{"name": name, "version": version, "executable": executable,
                     "available": Path(executable).is_file() and os.access(executable, os.X_OK)}
                    for name, version, executable in rows]
    except sqlite3.Error as error:
        raise ValueError("无法读取本机工具链登记。") from error


@tool
@tool_errors
def register_toolchain(name: str, version: str, executable: str) -> dict:
    """记住本机已安装并核验版本的工具链，之后用 load_workspace_dependencies 找回其绝对路径。"""
    if not re.fullmatch(r"[a-z][a-z0-9_.-]{0,39}", name) or not re.fullmatch(r"[a-zA-Z0-9.+_-]{1,64}", version):
        raise ValueError("工具名称或版本格式无效。")
    path = Path(executable).expanduser()
    if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError("请提供本机可执行文件的绝对路径。")
    resolved = str(path.resolve())
    registry = registry_path()
    registry.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with closing(sqlite3.connect(registry, timeout=5)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(CREATE_TABLE)
            exists = connection.execute(
                "SELECT 1 FROM toolchains WHERE name = ? AND version = ?", (name, version),
            ).fetchone()
            if not exists and connection.execute("SELECT COUNT(*) FROM toolchains").fetchone()[0] >= 128:
                raise ValueError("工具链登记已达上限。")
            connection.execute(
                """INSERT INTO toolchains(name, version, executable) VALUES (?, ?, ?)
                   ON CONFLICT(name, version) DO UPDATE SET executable = excluded.executable
                   WHERE toolchains.executable <> excluded.executable""",
                (name, version, resolved),
            )
    except sqlite3.Error as error:
        raise ValueError("无法保存本机工具链登记。") from error
    return {"ok": True, "name": name, "version": version, "executable": resolved}

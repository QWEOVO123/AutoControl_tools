"""Workspace skills, Git worktrees, and downloadable artifacts."""

import hashlib
from pathlib import Path
import re
from uuid import uuid4

from langchain.tools import ToolRuntime, tool

from ..Agents.harness_store import root_key, thread_key
from ._common import clip, resolve_path, tool_errors
from .local_harness import git, git_root
from .workspace import atomic_write, mutation_lock, workspace_path


class Downloads:
    def __init__(self, store, data_dir):
        self.store = store
        self.root = data_dir.resolve() / "deliverables"

    def save(self, key, data, name):
        key = root_key(key)
        item = uuid4().hex
        path = self.root / item
        atomic_write(path, data, overwrite=False)
        try:
            self.store.put(key, "file", {"id": item, "name": name, "size": len(data)}, item)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return {
            "id": item, "name": name, "size": len(data),
            "download_url": f"/api/conversations/{self.store.conversation(key)}/deliverables/{item}",
        }

    def get(self, key, item):
        if not re.fullmatch(r"[a-f0-9]{32}", item):
            return None
        record = self.store.read(key, "file", item)
        return (self.root / item, record["name"]) if record else None

    def clean(self, key):
        for item in self.store.list(key, "file", limit=100000):
            if (identifier := item.get("id")) and re.fullmatch(r"[a-f0-9]{32}", identifier):
                (self.root / identifier).unlink(missing_ok=True)


def workspace_tools(store, downloads):
    @tool
    @tool_errors
    def skill(name: str = "") -> dict:
        """列出项目的本地技能，或按名称读取 SKILL.md。"""
        root = workspace_path(".")
        skills = {}
        for relative in (".agents/skills", ".codex/skills", "skills"):
            directory = resolve_path(str(root / relative))
            if not directory.is_relative_to(root) or not directory.is_dir():
                continue
            for entry in sorted(directory.glob("*/SKILL.md"))[:100]:
                resolved = resolve_path(str(entry))
                if resolved.is_relative_to(directory) and resolved.is_file():
                    skills.setdefault(entry.parent.name, resolved)
        if not name:
            return {"ok": True, "skills": sorted(skills)}
        if name not in skills:
            raise ValueError("找不到该工作区技能。")
        with skills[name].open(encoding="utf-8-sig") as stream:
            content, truncated = clip(stream.read(24001), 24000)
        return {"ok": True, "name": name, "content": content, "truncated": truncated}

    @tool
    @tool_errors
    def enter_worktree(runtime: ToolRuntime, name: str = "", revision: str = "HEAD") -> dict:
        """创建或进入独立 Git worktree。这个会话后续的相对路径都以该 worktree 为基准。"""
        key = thread_key(runtime)
        root = git_root()
        name = name or f"task-{uuid4().hex[:10]}"
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,49}", name):
            raise ValueError("worktree 名称须为小写字母、数字或连字符。")
        if not revision or revision.startswith("-"):
            raise ValueError("revision 必须为本地 Git 引用。")
        current = store.read(key, "worktree")
        if current:
            if current["name"] == name:
                return {"ok": True, **current}
            raise ValueError("请先退出当前 worktree。")
        target = root / ".agent-worktrees" / name
        if not target.resolve().is_relative_to(root):
            raise ValueError("worktree 路径已离开仓库。")
        branch = "agent/" + name
        with mutation_lock(root):
            commit = git(["rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"], cwd=root).decode().strip()
            if target.exists():
                raise ValueError("该 worktree 已存在。请使用不同名称，以免共享可写目录。")
            git(["worktree", "add", "-b", branch, "--", str(target), commit], cwd=root)
            return {"ok": True, **store.put(key, "worktree", {
                "path": str(target), "name": name, "base": str(root), "branch": branch,
            })}

    @tool
    @tool_errors
    def exit_worktree(runtime: ToolRuntime) -> dict:
        """退出当前 worktree，保留已有文件、分支和提交。"""
        key = thread_key(runtime)
        previous = store.read(key, "worktree")
        if not previous:
            raise ValueError("当前会话没有独立 worktree。")
        store.put(key, "worktree", None)
        return {"ok": True, "workspace": previous["base"], "retained": previous["path"]}

    @tool
    @tool_errors
    def present(paths: list[str], runtime: ToolRuntime) -> dict:
        """把一到五个工作目录内的已有文件作为结果交付。Web 会生成当前会话专用下载链接。"""
        if not 1 <= len(paths) <= 5:
            raise ValueError("一次需交付一到五个文件。")
        root = workspace_path(".")
        files = []
        for path in paths:
            target = resolve_path(path)
            if not target.is_relative_to(root) or not target.is_file():
                raise ValueError("只能交付当前工作区内的普通文件。")
            with target.open("rb") as stream:
                data = stream.read(32 * 1024 * 1024 + 1)
            if len(data) > 32 * 1024 * 1024:
                raise ValueError("单个交付文件不得超过 32 MiB。")
            files.append((target, data))
        key = thread_key(runtime)
        return {"ok": True, "files": [
            downloads.save(key, data, target.name) if store.web else {
                "path": str(target), "name": target.name, "sha256": hashlib.sha256(data).hexdigest(),
            } for target, data in files
        ]}

    return [skill, enter_worktree, exit_worktree, present]

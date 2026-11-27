"""Harness-style file schemas, patch application, shell jobs, and workspace lookup."""

import base64
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Literal

from langchain.tools import ToolRuntime, tool
from langchain_core.tools import StructuredTool

from ._common import clip, resolve_path, tool_errors
from .file_tools import edit_file, find_files, read_file, search_text, write_file
from .jobs import JOBS
from .shell_tools import _working_directory, powershell_command
from .task_tools import _owner, _wait_for_job, job_cancel
from .workspace import mutation_lock, workspace_path

IMAGE_MAX_BYTES = 4 * 1024 * 1024


def image_data_url(path: Path) -> str:
    with path.open("rb") as stream:
        content = stream.read(IMAGE_MAX_BYTES + 1)
    if len(content) > IMAGE_MAX_BYTES:
        raise ValueError("本地图片上限为 4 MiB。")
    types = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpeg"), (b"GIF8", "gif"))
    mime = next((kind for prefix, kind in types if content.startswith(prefix)), None)
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        mime = "webp"
    if mime is None:
        raise ValueError("仅支持 PNG、JPEG、GIF 和 WebP。")
    return f"data:image/{mime};base64,{base64.b64encode(content).decode('ascii')}"


@tool(response_format="content_and_artifact")
def read_image(path: str) -> tuple[str, dict]:
    """读取本地图片，向支持视觉的 DeepSeek 模型提供图片。上限 4 MiB。"""
    try:
        target = resolve_path(path)
        image_data_url(target)
        return f"图片：{target.name}", {"local_image": str(target)}
    except (OSError, ValueError) as error:
        return f"读取图片失败：{error}", {}


def git(args, *, cwd=None, input_bytes=None, timeout=30):
    try:
        result = subprocess.run(
            ["git", *args], cwd=cwd or workspace_path("."), input=input_bytes, env=os.environ.copy(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError("Git 操作超时。") from error
    if result.returncode:
        raise ValueError(clip(result.stderr.decode("utf-8", errors="replace").strip(), 3000)[0] or "Git 操作失败。")
    return result.stdout


def git_root():
    root = git(["rev-parse", "--show-toplevel"]).decode("utf-8").rstrip("\r\n")
    return Path(root).resolve()


@tool
@tool_errors
def apply_patch(patch: str, path: str = ".") -> dict:
    """在指定目录应用 Git unified diff。先校验全部路径与补丁，再锁定目标文件并应用。"""
    contents = patch.encode("utf-8")
    if not contents or len(contents) > 1024 * 1024:
        raise ValueError("补丁必须非空且不超过 1 MiB。")
    cwd = resolve_path(path)
    # Git identifies all paths, including quoted names and rename pairs.
    metadata = git(["-c", "core.quotePath=false", "apply", "--numstat", "-z", "-"], cwd=cwd, input_bytes=contents)
    fields = iter(metadata.decode("utf-8").rstrip("\0").split("\0"))
    targets = []
    for field in fields:
        added, removed, name = field.split("\t", 2)
        if not added.isdecimal() or not removed.isdecimal():
            raise ValueError("仅支持文本补丁。")
        paths = [name] if name else [next(fields, ""), next(fields, "")]
        for item in paths:
            if not item or Path(item).is_absolute() or ".." in Path(item).parts:
                raise ValueError("补丁路径必须位于指定目录。")
            target = resolve_path(str(cwd / item))
            if not target.is_relative_to(cwd):
                raise ValueError("补丁目标必须位于指定目录。")
            targets.append(target)
    if not targets:
        raise ValueError("补丁未包含可修改的文件。")
    with mutation_lock(*targets):
        git(["apply", "--check", "-"], cwd=cwd, input_bytes=contents)
        git(["apply", "-"], cwd=cwd, input_bytes=contents)
    return {"ok": True, "paths": list(dict.fromkeys(str(item) for item in targets))}


@tool
@tool_errors
def str_replace_editor(
    command: Literal["view", "create", "str_replace", "insert"], path: str, text: str = "",
    old_text: str = "", line: int = 1, expected_version: str | None = None,
) -> dict:
    """查看、创建、替换或插入文本。insert 在指定行之后插入，line=0 表示在开头插入。"""
    if command == "view":
        return read_file.func(path, max(1, line), 200)
    if command == "create":
        return write_file.func(path, text)
    if command == "str_replace":
        return edit_file.func(path, old_text, text, expected_version=expected_version)
    if not text:
        raise ValueError("插入文本不能为空。")
    target = resolve_path(path)
    with mutation_lock(target):
        from ._common import read_text_bytes
        from .workspace import file_version

        original = read_text_bytes(target)
        lines = original.decode("utf-8-sig").splitlines(keepends=True)
        if not 0 <= line <= len(lines):
            raise ValueError("插入位置超出文件行数。")
        newline = "\r\n" if b"\r\n" in original else "\n"
        insertion = text.replace("\r\n", "\n").replace("\n", newline)
        if insertion and not insertion.endswith(newline):
            insertion += newline
        if line and not lines[line - 1].endswith(("\n", "\r")):
            lines[line - 1] += newline
        lines.insert(line, insertion)
        updated = ("\ufeff" if original.startswith(b"\xef\xbb\xbf") else "") + "".join(lines)
        return write_file.func(path, updated, True, expected_version or file_version(original))


def shell_args(shell: str, command: str) -> list[str]:
    if not command.strip():
        raise ValueError("command 不能为空。")
    if shell == "pwsh":
        return powershell_command(command)
    binary = shutil.which("bash")
    if not binary:
        raise ValueError("找不到 Bash，请检查 PATH。")
    return [binary, "-c", command]


def shell_tool(shell):
    @tool_errors
    def run(
        command: str, runtime: ToolRuntime, workdir: str = ".", timeout_seconds: float | None = 120,
        run_in_background: bool = False,
    ) -> dict:
        """运行一次性 Shell 命令。后台模式立即返回 job_id，可用 job_output 查询。"""
        job = JOBS.start(_owner(runtime), shell_args(shell, command), _working_directory(workdir), timeout_seconds)
        if not run_in_background:
            job.done.wait()
        return job.snapshot()

    async def arun(
        command: str, runtime: ToolRuntime, workdir: str = ".", timeout_seconds: float | None = 120,
        run_in_background: bool = False,
    ) -> dict:
        import asyncio

        job = None
        try:
            job = JOBS.start(_owner(runtime), shell_args(shell, command), _working_directory(workdir), timeout_seconds)
            if not run_in_background:
                await _wait_for_job(job)
            return job.snapshot()
        except asyncio.CancelledError:
            if job is not None:
                job.cancel.set()
            raise
        except (OSError, ValueError) as error:
            return {"ok": False, "error": str(error)}

    return StructuredTool.from_function(run, coroutine=arun, name=shell)


@tool
def job_list(runtime: ToolRuntime) -> dict:
    """列出当前会话的后台任务 ID、状态、目录和退出码。"""
    return {"ok": True, "jobs": JOBS.list(_owner(runtime))}


@tool
@tool_errors
def load_workspace_dependencies(path: str = ".") -> dict:
    """检查工作目录中的项目清单及可用的本地工具链。"""
    root = resolve_path(path)
    if not root.is_dir():
        raise ValueError("path 必须是目录。")
    manifests = (
        "pyproject.toml", "requirements.txt", "uv.lock", "package.json", "package-lock.json", "pnpm-lock.yaml",
        "Cargo.toml", "go.mod", "pom.xml", "Gemfile", "composer.json", "Makefile", "Dockerfile",
    )
    return {
        "ok": True, "workspace": str(root), "python": sys.executable,
        "manifests": [name for name in manifests if (root / name).is_file()],
        "executables": {name: path for name in ("git", "uv", "node", "npm", "pnpm", "cargo", "go", "docker") if (path := shutil.which(name))},
    }


LOCAL_HARNESS_TOOLS = [
    read_file.model_copy(update={"name": "read"}),
    write_file.model_copy(update={"name": "write"}),
    edit_file.model_copy(update={"name": "edit"}),
    find_files.model_copy(update={"name": "glob"}),
    search_text.model_copy(update={"name": "grep"}),
    job_cancel.model_copy(update={"name": "job_kill"}),
    job_list, shell_tool("pwsh"), shell_tool("bash"),
    apply_patch, str_replace_editor, read_image, load_workspace_dependencies,
]

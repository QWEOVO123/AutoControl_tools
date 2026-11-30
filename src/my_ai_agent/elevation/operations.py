"""Tool implementations available to the independent elevation executor."""

import json
import os
from pathlib import Path
import stat
import sys

from ..Tools import edit_file, execute_python, execute_shell, find_files, list_directory, read_file, write_file
from ..Tools.jobs import JOBS
from ..Tools.workspace import WORKSPACE
from ..redaction import redact_secrets


TOOLS = {item.name: item for item in (
    read_file, list_directory, find_files, write_file, edit_file, execute_shell, execute_python,
)}
FILE_PATHS = {"list_directory", "find_files", "read_file", "write_file", "edit_file"}
APPROVABLE_TOOLS = {*TOOLS, "workflow"}


def trusted_path(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("提权操作需要明确的绝对路径。")
    if os.name == "nt":
        if len(path.drive) != 2 or not path.drive.endswith(":"):
            raise ValueError("Windows 提权路径须在本机卷上。")
    else:
        for part in (*reversed(path.parents), path):
            try:
                info = part.lstat()
            except FileNotFoundError:
                break
            if stat.S_ISLNK(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError(f"提权路径须由 root 控制且不能经过符号链接：{part}")
    return str(path)


def prepare(tool_name, arguments):
    if tool_name == "workflow":
        steps = arguments.get("steps") if isinstance(arguments, dict) else None
        if not isinstance(steps, list) or not 1 <= len(steps) <= 8 or set(arguments) != {"steps"}:
            raise ValueError("提权工作流需要 1–8 个明确列出的步骤。")
        prepared = []
        for step in steps:
            if (not isinstance(step, dict) or set(step) != {"tool", "arguments"}
                    or not isinstance(step["tool"], str) or step["tool"] not in TOOLS):
                raise ValueError("提权工作流步骤须指定一个可提权工具及固定参数。")
            prepared.append({"tool": step["tool"], "arguments": prepare(step["tool"], step["arguments"])})
        if sum(step["arguments"].get("timeout_seconds", 0) for step in prepared) > 120:
            raise ValueError("提权工作流的命令超时合计不能超过 120 秒。")
        return {"steps": prepared}
    tool = TOOLS.get(tool_name)
    if tool is None or not isinstance(arguments, dict):
        raise ValueError("此工具未开放提权执行。")
    schema = tool.tool_call_schema
    if arguments.keys() - schema.model_fields.keys():
        raise ValueError("工具参数包含未知字段。")
    values = schema.model_validate(arguments).model_dump()
    if tool_name in FILE_PATHS:
        values["path"] = trusted_path(values["path"])
        target = Path(values["path"])
        if tool_name in {"read_file", "write_file", "edit_file"} and target.exists() and not target.is_file():
            raise ValueError("提权文件工具只接受普通文件。")
        if tool_name == "edit_file" and not values["expected_version"]:
            raise ValueError("提权编辑前请先读取文件并提供版本。")
        if tool_name == "write_file" and values["overwrite"] and not values["expected_version"]:
            raise ValueError("提权覆盖前请先读取文件并提供版本。")
    else:
        values["workdir"] = trusted_path(values["workdir"])
        if tool_name == "execute_python" and (values["background"] or not values["timeout_seconds"]):
            raise ValueError("提权 Python 需要前台执行和明确超时。")
        if not 1 <= values["timeout_seconds"] <= 120:
            raise ValueError("提权命令超时须为 1–120 秒。")
    return values


def execute(tool_name, arguments, request_id):
    try:
        values = prepare(tool_name, arguments)
        if tool_name == "workflow":
            results = []
            for step in values["steps"]:
                result = execute(step["tool"], step["arguments"], request_id)
                results.append(result)
                if not result.get("ok"):
                    return bounded_result({"ok": False, "results": results})
            return bounded_result({"ok": True, "results": results})
        tool = TOOLS[tool_name]
        if tool_name == "execute_python":
            command = [sys.executable, "-I", "-u", "-c", values["code"], *(values["arguments"] or ())]
            job = JOBS.start(request_id, command, Path(values["workdir"]), values["timeout_seconds"])
            job.done.wait()
            return bounded_result(job.snapshot())
        workspace = WORKSPACE.set(Path(os.environ.get("SystemRoot", "C:/Windows")) if os.name == "nt" else Path("/"))
        try:
            result = tool.func(**values)
        finally:
            WORKSPACE.reset(workspace)
        return bounded_result(result)
    except (ValueError, OSError) as error:
        return {"ok": False, "error": redact_secrets(str(error))[:1000]}


def bounded_result(result):
    output = json.dumps(result, ensure_ascii=False, default=str)
    if len(output) <= 24000:
        return json.loads(redact_secrets(output))
    return {"ok": result.get("ok", False), "truncated": True, "preview": redact_secrets(output[:24000])}

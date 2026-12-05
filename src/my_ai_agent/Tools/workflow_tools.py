"""Bounded workflow composition and programmatic tool calls."""

import json
import inspect
import queue
import subprocess
import sys
from threading import Thread
import time
from uuid import uuid4

from langchain.tools import ToolRuntime, tool
from langchain_core.messages import ToolMessage

from ._common import tool_errors
from .integration_tools import bounded_json
from .shell_tools import _process_options, _stop_process_tree
from .workspace import workspace_path


PROGRAM = """
import contextlib, json, sys
wire = sys.stdout
def send(value):
    print(json.dumps(value, ensure_ascii=False, default=str), file=wire, flush=True)
def call(tool, **arguments):
    send({"tool": tool, "arguments": arguments})
    return json.loads(input())
request = json.loads(input())
scope = {"call": call}
try:
    with contextlib.redirect_stdout(sys.stderr):
        exec(compile(request["code"], "<agent-workflow>", "exec"), scope)
    send({"result": scope.get("result")})
except Exception as error:
    send({"error": str(error)})
"""

COMPOSABLE_TOOLS = {
    "read_file", "write_file", "edit_file", "find_files",
    "search_text", "apply_patch", "str_replace_editor", "list_directory", "math_compute", "get_current_time",
    "get_system_info", "multiply", "web_search", "web_fetch", "skill", "lsp", "context_search", "context_read",
    "session_event_trace", "job_list", "team_task_get", "team_task_list",
    "team_task_create", "team_task_update", "list_agents", "list_workspace", "get_goal", "load_workspace_dependencies",
}
LEGACY_NAMES = {
    "read": "read_file", "write": "write_file", "edit": "edit_file",
    "glob": "find_files", "grep": "search_text",
    "session_event_search": "context_search", "session_event_read": "context_read",
}


def workflow_tools(catalog):
    def invoke(name, arguments, runtime):
        if not isinstance(name, str):
            raise ValueError("该工具未开放给程序化编排。")
        name = LEGACY_NAMES.get(name, name)
        if name not in COMPOSABLE_TOOLS:
            raise ValueError("该工具未开放给程序化编排。")
        if not isinstance(arguments, dict) or "runtime" in arguments:
            raise ValueError("arguments 必须是工具参数对象。")
        action = next((item for item in catalog(runtime) if item.name == name), None)
        if action is None or action.func is None:
            raise ValueError(f"工具 {name} 当前不可用。")
        if "runtime" in inspect.signature(action.func).parameters:
            arguments = {**arguments, "runtime": runtime}
        result = action.invoke({"name": name, "args": arguments, "id": uuid4().hex, "type": "tool_call"})
        if isinstance(result, ToolMessage):
            content = result.content
            if isinstance(content, str):
                try:
                    return json.loads(content)
                except json.JSONDecodeError:
                    return content
            return content
        return result

    @tool
    @tool_errors
    def workflow(steps: list[dict], runtime: ToolRuntime) -> dict:
        """依次编排工具调用。每一步包含 tool、arguments，可用 {"from_step": 0, "field": "path"} 引用前一步结果。"""
        if not 1 <= len(steps) <= 15:
            raise ValueError("工作流必须包含 1–15 步。")
        results = []
        for step in steps:
            arguments = step.get("arguments", {})
            if not isinstance(arguments, dict):
                raise ValueError("步骤的 arguments 必须为对象。")
            current = {}
            for key, value in arguments.items():
                if isinstance(value, dict) and "from_step" in value:
                    index = value["from_step"]
                    if type(index) is not int or not 0 <= index < len(results):
                        raise ValueError("from_step 必须指向一个已完成的步骤。")
                    field = value.get("field")
                    record = results[index]
                    if field is not None:
                        if not isinstance(record, dict) or field not in record:
                            raise ValueError("引用的结果没有该字段。")
                        record = record[field]
                    current[key] = record
                else:
                    current[key] = value
            output = invoke(step.get("tool"), current, runtime)
            results.append(output)
            if isinstance(output, dict) and output.get("ok") is False:
                return {"ok": False, "failed_step": len(results) - 1, "results": bounded_json(results)}
        return {"ok": True, "results": bounded_json(results)}

    @tool
    @tool_errors
    def run_code(code: str, runtime: ToolRuntime, timeout_seconds: int = 60) -> dict:
        """运行一段 Python 程序来编排本机工具。使用 call("read", path="...") 调用工具，把返回值赋给 result。"""
        if not 1 <= timeout_seconds <= 120 or not 1 <= len(code) <= 24000:
            raise ValueError("程序长度或超时设置超出范围。")
        options = _process_options(workspace_path("."))
        # Keep service credentials out of this child unless the operator exposes them via other host tools.
        options["env"] = {key: value for key, value in options["env"].items() if key.upper() in {
            "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "PYTHONUTF8", "PYTHONIOENCODING",
        }}
        options.update(stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        process = subprocess.Popen([sys.executable, "-I", "-X", "utf8", "-u", "-c", PROGRAM], **options)
        messages = queue.Queue(maxsize=40)

        def read_protocol():
            try:
                while line := process.stdout.readline(262145):
                    try:
                        messages.put(line, timeout=0.5)
                    except queue.Full:
                        break
            finally:
                try:
                    messages.put(None, timeout=0.5)
                except queue.Full:
                    pass

        def send(value):
            process.stdin.write((json.dumps(value, ensure_ascii=False, default=str) + "\n").encode("utf-8"))
            process.stdin.flush()

        reader = Thread(target=read_protocol, daemon=True)
        reader.start()
        deadline = time.monotonic() + timeout_seconds
        try:
            send({"code": code})
            for _ in range(31):
                try:
                    line = messages.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    raise ValueError("程序化工具调用超时。") from None
                if line is None or len(line) > 262144:
                    raise ValueError("程序未返回有效的结果。")
                value = json.loads(line)
                if "error" in value:
                    return {"ok": False, "error": str(value["error"])[:1500]}
                if "result" in value:
                    return {"ok": True, "result": bounded_json(value["result"])}
                try:
                    output = invoke(value.get("tool"), value.get("arguments"), runtime)
                except (TypeError, ValueError) as error:
                    output = {"ok": False, "error": str(error)}
                send(bounded_json(output, 32000))
            raise ValueError("每段程序最多调用 30 次工具。")
        finally:
            if process.poll() is None:
                _stop_process_tree(process)
            process.stdin.close()
            process.stdout.close()
            reader.join(timeout=1)

    return [workflow, run_code]

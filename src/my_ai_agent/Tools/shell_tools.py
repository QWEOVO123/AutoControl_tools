"""Foreground shell execution with bounded output and process-tree timeouts."""

import base64
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
from typing import Literal

from langchain_core.tools import tool

from ._common import check_limit, tool_errors
from .output import output_page
from .workspace import workspace_path


def _stop_process_tree(process: subprocess.Popen) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW, timeout=10, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()
    process.wait()


def _working_directory(workdir: str) -> Path:
    directory = workspace_path(workdir)
    if not directory.is_dir():
        raise ValueError("workdir 必须是已存在的目录。")
    return directory


Shell = Literal["auto", "bash", "pwsh"]


def _process_options(directory: Path) -> dict:
    platform_options = (
        {"creationflags": subprocess.CREATE_NO_WINDOW}
        if os.name == "nt" else {"start_new_session": True}
    )
    return {
        "cwd": directory,
        "env": {**{k: v for k, v in os.environ.items() if k not in {"BASH_ENV", "ENV", "SHELLOPTS", "BASHOPTS"}},
                "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
        "stdin": subprocess.DEVNULL,
        **platform_options,
    }


def _shell_command(command: str, shell: Shell = "auto") -> list[str]:
    if not command.strip():
        raise ValueError("command 不能为空。")
    if shell == "pwsh" or (shell == "auto" and os.name == "nt"):
        return powershell_command(command)
    bash = shutil.which("bash")
    if not bash:
        raise ValueError("找不到 Bash，请安装 Bash 或显式选择 shell=pwsh。")
    return [bash, "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", command]


def powershell_command(command: str) -> list[str]:
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell:
        raise ValueError("找不到 PowerShell，请安装 PowerShell 或检查 PATH。")
    script = (
        "$ErrorActionPreference = 'Stop'\n"
        "$global:LASTEXITCODE = 0\n"
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
        "$OutputEncoding = [Console]::OutputEncoding\n"
        f"{command}\n"
        "exit $LASTEXITCODE\n"
    )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]


@tool
@tool_errors
def execute_shell(
    command: str, workdir: str = ".", timeout_seconds: int = 30, max_output_chars: int = 12000,
    shell: Shell = "auto",
) -> dict:
    """同步执行短命令。默认 Windows 用 PowerShell，Linux 用 Bash（errexit、pipefail）。

    可显式选择 bash 或 pwsh。每次进程独立，使用 workdir 指定目录。长期任务使用 job_start。
    timeout_seconds 为 1..120，超时终止进程树；max_output_chars 为 1..20000，分别限制 stdout/stderr。
    exit_code 是脚本退出状态。stdout/stderr 的 text 是输出，截断时可用后台任务保留分页输出。
    Shell 拥有当前用户权限，并非沙箱；只执行已获用户授权的操作，不读取或打印密钥。
    """
    check_limit(timeout_seconds, "timeout_seconds", 120)
    check_limit(max_output_chars, "max_output_chars", 20000)
    directory = _working_directory(workdir)
    args = _shell_command(command, shell)
    timed_out = False
    # Files avoid accumulating an unbounded command output in Python memory.
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        with subprocess.Popen(
            args, stdout=stdout, stderr=stderr, **_process_options(directory),
        ) as process:
            try:
                process.wait(timeout=timeout_seconds)
            except subprocess.TimeoutExpired:
                timed_out = True
                _stop_process_tree(process)
            output = []
            truncated = False
            for stream in (stdout, stderr):
                stream.seek(0)
                value = stream.read(max_output_chars * 4 + 1).decode("utf-8", errors="replace")
                truncated = truncated or len(value) > max_output_chars
                output.append(value[:max_output_chars])
    return {
        "ok": process.returncode == 0 and not timed_out, "shell": args[0],
        "workdir": str(directory), "exit_code": process.returncode,
        "stdout": output_page(output[0]), "stderr": output_page(output[1]),
        "timed_out": timed_out, "truncated": truncated,
    }

"""Persistent per-session pseudoterminals."""

import os
import shutil
import signal
import subprocess
from threading import RLock, Thread
from typing import Literal
from uuid import uuid4

from langchain.tools import ToolRuntime, tool

from ..Agents.harness_store import thread_key
from ._common import check_limit, tool_errors
from .jobs import OutputBuffer
from .shell_tools import _stop_process_tree, _working_directory


def human_terminal_owner(thread):
    return thread + ":user-terminal"


class Terminal:
    def __init__(self, owner, shell, cwd):
        self.owner, self.cwd, self.shell = owner, cwd, shell
        self.id = uuid4().hex
        self.output = OutputBuffer()
        self.lock = RLock()
        self.closed = False
        executable = shutil.which(shell)
        if not executable and shell == "pwsh":
            executable = shutil.which("powershell")
        if not executable:
            raise ValueError(f"未找到 {shell}。")
        args = [executable, *(("-NoLogo", "-NoProfile") if shell == "pwsh" else ("--noprofile", "--norc", "-i"))]
        if os.name == "nt":
            try:
                from winpty import PtyProcess
            except ImportError as error:
                raise ValueError("Windows PTY 需要安装 terminal 可选依赖。") from error
            self.process = PtyProcess.spawn(args, cwd=str(cwd), dimensions=(28, 100))
        else:
            import pty
            self.master, slave = pty.openpty()
            try:
                self.process = subprocess.Popen(args, stdin=slave, stdout=slave, stderr=slave, cwd=cwd, start_new_session=True)
            except BaseException:
                os.close(self.master)
                raise
            finally:
                os.close(slave)
        Thread(target=self._read, daemon=True, name=f"agent-pty-{self.id[:8]}").start()

    def _read(self):
        try:
            while True:
                text = self.process.read() if os.name == "nt" else os.read(self.master, 8192).decode("utf-8", "replace")
                if not text:
                    break
                with self.lock:
                    self.output.append(text)
        except (OSError, EOFError):
            pass

    def alive(self):
        return not self.closed and (self.process.isalive() if os.name == "nt" else self.process.poll() is None)

    def send(self, text):
        with self.lock:
            if not self.alive():
                raise ValueError("终端已经结束。")
            if os.name == "nt":
                self.process.write(text)
            else:
                os.write(self.master, text.encode("utf-8"))

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            if os.name == "nt":
                self.process.close(force=True)
            else:
                try:
                    _stop_process_tree(self.process)
                finally:
                    os.close(self.master)

    def snapshot(self):
        return {"id": self.id, "shell": self.shell, "workdir": str(self.cwd), "running": self.alive()}

    def read(self, offset, max_chars):
        check_limit(max_chars, "max_chars", 16000)
        with self.lock:
            return {**self.snapshot(), **self.output.read(offset, max_chars)}


class Terminals:
    def __init__(self):
        self.lock = RLock()
        self.items = {}

    def open(self, owner, shell, workdir):
        with self.lock:
            if sum(item.owner == owner for item in self.items.values()) >= 4 or len(self.items) >= 24:
                raise ValueError("终端数量已到上限，请关闭不再使用的终端。")
            item = Terminal(owner, shell, _working_directory(workdir))
            self.items[item.id] = item
            return item

    def get(self, owner, terminal_id):
        with self.lock:
            item = self.items.get(terminal_id)
            if item is None or item.owner != owner:
                raise ValueError("当前会话没有此终端。")
            return item

    def list(self, owner):
        with self.lock:
            return [item.snapshot() for item in self.items.values() if item.owner == owner]

    def close(self, owner=None, terminal_id=None, *, include_owned=False):
        with self.lock:
            items = [
                item for item in self.items.values()
                if (owner is None or item.owner == owner or (
                    include_owned and item.owner.startswith(owner + ":")
                )) and (terminal_id is None or terminal_id == item.id)
            ]
            for item in items:
                del self.items[item.id]
        for item in items:
            item.close()


def terminal_tools(terminals):
    @tool
    @tool_errors
    def terminal_open(runtime: ToolRuntime, shell: Literal["bash", "pwsh"] | None = None, workdir: str = ".") -> dict:
        """打开当前会话专用的持续 PTY，目录和变量在后续调用之间保留。"""
        item = terminals.open(thread_key(runtime), shell or ("pwsh" if os.name == "nt" else "bash"), workdir)
        return {"ok": True, **item.snapshot()}

    @tool
    @tool_errors
    def terminal_send(terminal_id: str, text: str, runtime: ToolRuntime, newline: bool = True) -> dict:
        """向指定终端发送输入。newline 默认附加回车，可用 terminal_read 查看输出。"""
        if len(text) > 16000:
            raise ValueError("一次最多发送 16000 个字符。")
        item = terminals.get(thread_key(runtime), terminal_id)
        item.send(text + (("\r" if os.name == "nt" else "\n") if newline else ""))
        return {"ok": True, **item.snapshot()}

    @tool
    @tool_errors
    def terminal_read(terminal_id: str, runtime: ToolRuntime, offset: int = 0, max_chars: int = 8000) -> dict:
        """分页读取终端输出，继续读取时使用 next_offset。"""
        item = terminals.get(thread_key(runtime), terminal_id)
        return {"ok": True, **item.read(offset, max_chars)}

    @tool
    def terminal_list(runtime: ToolRuntime) -> dict:
        """查看该会话已打开的终端。"""
        return {"ok": True, "terminals": terminals.list(thread_key(runtime))}

    @tool
    @tool_errors
    def terminal_signal(terminal_id: str, runtime: ToolRuntime, action: Literal["interrupt", "eof"] = "interrupt") -> dict:
        """向持续终端发送 Ctrl-C 或 EOF。"""
        item = terminals.get(thread_key(runtime), terminal_id)
        if action == "interrupt" and os.name != "nt":
            os.killpg(item.process.pid, signal.SIGINT)
        else:
            item.send("\x03" if action == "interrupt" else "\x1a" if os.name == "nt" else "\x04")
        return {"ok": True, **item.snapshot()}

    @tool
    @tool_errors
    def terminal_close(terminal_id: str, runtime: ToolRuntime) -> dict:
        """关闭指定终端并释放其进程。"""
        owner = thread_key(runtime)
        terminals.get(owner, terminal_id)
        terminals.close(owner, terminal_id)
        return {"ok": True}

    @tool
    def user_terminal_list(runtime: ToolRuntime) -> dict:
        """只读列出用户在当前会话中打开的终端。"""
        from ..Agents.harness_store import root_key
        return {"ok": True, "terminals": terminals.list(human_terminal_owner(root_key(thread_key(runtime))))}

    @tool
    @tool_errors
    def user_terminal_read(terminal_id: str, runtime: ToolRuntime, offset: int = 0, max_chars: int = 8000) -> dict:
        """只读查询当前会话的用户终端输出。"""
        from ..Agents.harness_store import root_key
        terminal = terminals.get(human_terminal_owner(root_key(thread_key(runtime))), terminal_id)
        return {"ok": True, **terminal.read(offset, max_chars)}

    return [
        terminal_open, terminal_send, terminal_read, terminal_list, terminal_signal, terminal_close,
        user_terminal_list, user_terminal_read,
    ]

"""Launch a one-shot Windows helper with the OS consent dialog."""

import base64
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys

from .operations import execute


class ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE),
    ]


def is_admin():
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def system_directory():
    directory = ctypes.create_unicode_buffer(32768)
    if not ctypes.windll.kernel32.GetSystemDirectoryW(directory, len(directory)):
        raise ctypes.WinError()
    return Path(directory.value)


def verify_installation():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    open_file.restype = wintypes.HANDLE
    invalid = ctypes.c_void_p(-1).value
    roots = {Path(sys.executable), Path(__file__).parent.parent, Path(sys.prefix)}
    roots.update(Path(entry) for entry in sys.path if entry and Path(entry).exists())
    parents = {parent for root in roots for parent in root.parents}
    for path in roots | parents:
        permissions = (0x10000, 0x40000, 0x80000)  # DELETE, WRITE_DAC, WRITE_OWNER
        if path in roots:
            permissions += (0x2, 0x4)  # write/append, or add file/subdirectory
        if path in parents:
            permissions += (0x40,)  # FILE_DELETE_CHILD
        for access in permissions:
            handle = open_file(str(path), access, 7, None, 3, 0x02000000, None)
            if handle != invalid:
                kernel.CloseHandle(wintypes.HANDLE(handle))
                raise ValueError("请使用普通用户无法修改的 Python 安装和工具包来运行提权助手。")
            if ctypes.get_last_error() != 5:
                raise ValueError("无法确认 Windows 提权助手安装目录的权限。")


def elevate(tool, arguments, request_id):
    try:
        verify_installation()
    except ValueError as error:
        return {"ok": False, "error": str(error)}
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(135)
        token = secrets.token_hex(32)
        payload = base64.urlsafe_b64encode(json.dumps(
            [tool, arguments, request_id, listener.getsockname()[1], token], ensure_ascii=False,
        ).encode()).decode("ascii")
        if len(payload) > 24000:
            return {"ok": False, "error": "Windows 提权参数过长。"}
        args = subprocess.list2cmdline(["-I", "-m", "my_ai_agent.elevation.windows", payload])
        info = ShellExecuteInfo(
            cbSize=ctypes.sizeof(ShellExecuteInfo), fMask=0x40 | 0x100, lpVerb="runas",
            lpFile=sys.executable, lpParameters=args,
            lpDirectory=str(system_directory()), nShow=0,
        )
        shell = ctypes.WinDLL("shell32", use_last_error=True)
        launch = shell.ShellExecuteExW
        launch.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
        launch.restype = wintypes.BOOL
        if not launch(ctypes.byref(info)):
            if ctypes.get_last_error() == 1223:
                return {"ok": False, "error": "用户取消了 UAC。"}
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            channel, _ = listener.accept()
            with channel, channel.makefile("rb") as stream:
                channel.settimeout(5)
                reply = json.loads(stream.readline(150000))
                if not secrets.compare_digest(reply["token"], token):
                    raise ValueError("提权助手响应无效。")
                return reply["result"]
        finally:
            if info.hProcess:
                ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(info.hProcess))


def main():
    if len(sys.argv) != 2 or not is_admin():
        raise SystemExit(2)
    tool, arguments, request_id, port, token = json.loads(base64.urlsafe_b64decode(sys.argv[1]))
    directory = system_directory()
    for name in tuple(os.environ):
        if name.startswith(("PYTHON", "DEEPSEEK_", "AGENT_")):
            del os.environ[name]
    os.environ["SystemRoot"] = str(directory.parent)
    os.environ["PATH"] = str(directory) + ";" + str(directory / "WindowsPowerShell" / "v1.0")
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    result = execute(tool, arguments, request_id)
    with socket.create_connection(("127.0.0.1", port), timeout=5) as channel:
        channel.sendall((json.dumps({"token": token, "result": result}) + "\n").encode())


if __name__ == "__main__":
    main()

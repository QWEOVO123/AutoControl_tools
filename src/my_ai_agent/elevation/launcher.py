"""Start the approval process and an ordinary-privilege Web worker."""

import argparse
import asyncio
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
from urllib.parse import urlsplit

import uvicorn

from .broker import create_broker
from .operations import execute, trusted_path


def linux_worker(user):
    import pwd

    if os.geteuid() != 0 or not user:
        raise SystemExit("Linux 请用 root 运行启动器，并用 --worker-user 指定专用普通账号。")
    try:
        account = pwd.getpwnam(user)
    except KeyError:
        raise SystemExit("普通执行账号不存在。") from None
    if not account.pw_uid or not account.pw_gid:
        raise SystemExit("普通执行账号及其主组须为非 root。")
    # The repository used by the worker can be writable. The code loaded by
    # the privileged launcher and its interpreter must live in a separate installation.
    for path in (Path(__file__).resolve(), Path(sys.prefix).resolve(), Path(sys.executable).resolve()):
        trusted_path(path)
    binary = Path("/usr/bin/setpriv")
    if not binary.is_file():
        raise SystemExit("Linux 需要 util-linux 的 setpriv。")
    prefix = [
        str(binary), "--reuid", str(account.pw_uid), "--regid", str(account.pw_gid), "--clear-groups",
        "--no-new-privs", "--bounding-set=-all", "--inh-caps=-all", "--ambient-caps=-all",
    ]
    return prefix, account


async def supervise(app, listener, worker):
    server = uvicorn.Server(uvicorn.Config(app))

    async def watch_worker():
        while worker.poll() is None:
            await asyncio.sleep(0.5)
        server.should_exit = True

    watcher = asyncio.create_task(watch_worker())
    try:
        await server.serve(sockets=[listener])
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)


def main():
    parser = argparse.ArgumentParser(description="启动普通权限工作台和独立的网页提权审批入口。")
    parser.add_argument("--worker-user")
    parser.add_argument("--approval-port", type=int, default=8765)
    parser.add_argument("--approval-url", default="http://localhost:8765")
    parser.add_argument("--approval-key-hash-file", type=Path, required=True)
    parser.add_argument("--approval-socket", type=Path)
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    args = parser.parse_args()
    origin = args.approval_url.rstrip("/")
    parsed = urlsplit(origin)
    if (parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path
            or not parsed.hostname or (parsed.scheme != "https" and origin != f"http://localhost:{args.approval_port}")):
        parser.error("审批地址须为独立 HTTPS origin，或本机 http://localhost:<审批端口>。")
    key_file = args.approval_key_hash_file.resolve(strict=True)
    address = None
    if sys.platform == "linux":
        if args.approval_socket is None or parsed.scheme != "https":
            parser.error("Linux 需要 --approval-socket 和独立的 HTTPS 审批地址。")
        prefix, account = linux_worker(args.worker_user)
        executor = execute
        address = Path(trusted_path(args.approval_socket))
        if not address.parent.is_dir() or address.exists():
            parser.error("审批 socket 的父目录需预先创建，socket 路径须为空。")
        trusted_path(key_file)
        if key_file.stat().st_mode & 0o077:
            parser.error("审批密钥文件必须仅 root 可读写。")
        worker_env = {
            name: value for name, value in os.environ.items()
            if name.startswith(("AGENT_", "DEEPSEEK_", "LC_")) or name == "LANG"
        }
        worker_env.update(HOME=account.pw_dir, USER=account.pw_name, LOGNAME=account.pw_name,
                          PATH="/usr/local/bin:/usr/bin:/bin")
        for name in tuple(os.environ):
            if name.startswith(("PYTHON", "LD_", "DEEPSEEK_", "AGENT_")) or name in {"ENV", "BASH_ENV", "TMPDIR"}:
                del os.environ[name]
        os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    elif sys.platform == "win32":
        from .windows import elevate, is_admin

        if is_admin():
            parser.error("请从普通 Windows 桌面启动。提权执行时会显示 UAC。")
        prefix, executor = [], elevate
        worker_env = dict(os.environ)
    else:
        parser.error("当前操作系统不支持提权启动器。")
    approval_key_hash = key_file.read_text(encoding="utf-8").strip().lower()
    if len(approval_key_hash) != 64 or any(ch not in "0123456789abcdef" for ch in approval_key_hash):
        parser.error("审批密钥文件须包含随机密钥的 SHA-256 十六进制摘要。")
    public_workbench = worker_env.get("AGENT_PUBLIC_ORIGIN")
    if public_workbench and urlsplit(public_workbench).hostname == parsed.hostname:
        parser.error("审批页和工作台需使用不同的主机名。")
    worker_key = secrets.token_urlsafe(32)
    worker_env.update({
        "AGENT_ELEVATION_BROKER": f"http://127.0.0.1:{args.approval_port}" if address is None else "",
        "AGENT_ELEVATION_SOCKET": str(address) if address else "",
        "AGENT_ELEVATION_ORIGIN": origin, "AGENT_ELEVATION_WORKER_KEY": worker_key,
    })
    with socket.socket(socket.AF_UNIX if address else socket.AF_INET) as listener:
        listener.bind(str(address) if address else ("127.0.0.1", args.approval_port))
        try:
            if address:
                address.chmod(0o666)
            worker = subprocess.Popen(
                [*prefix, sys.executable, "-I", "-m", "my_ai_agent.web.cli"],
                env=worker_env, cwd=args.workspace,
            )
            try:
                app = create_broker(worker_key, approval_key_hash, origin, executor)
                asyncio.run(supervise(app, listener, worker))
            finally:
                if worker.poll() is None:
                    worker.terminate()
                    try:
                        worker.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        worker.kill()
                        worker.wait()
        finally:
            if address:
                address.unlink(missing_ok=True)


if __name__ == "__main__":
    main()

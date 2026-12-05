"""Best-effort Linux listener discovery scoped to a job's process group."""

import os
from pathlib import Path
import sys


def job_processes(pid, alive):
    result = {"pid": pid, "pgid": pid if os.name == "posix" else None,
              "process_alive": alive, "listening_ports": None}
    if sys.platform == "linux":
        result["listening_ports"] = linux_tcp_listeners(pid) if alive else []
    return result


def linux_tcp_listeners(pgid):
    owners = {}
    proc = Path("/proc")
    try:
        entries = list(proc.iterdir())
    except OSError:
        return None
    for entry in entries:
        if not entry.name.isdecimal():
            continue
        try:
            # The command name can contain whitespace or parentheses.
            fields = (entry / "stat").read_text(errors="replace").rsplit(")", 1)[1].split()
            if fields[2:4] != [str(pgid), str(pgid)]:
                continue
            for fd in (entry / "fd").iterdir():
                try:
                    target = os.readlink(fd)
                except OSError:
                    continue
                if target.startswith("socket:["):
                    owners.setdefault(target[8:-1], set()).add(int(entry.name))
        except (OSError, IndexError):
            continue
    matches = set()
    for table, family in (("tcp", "ipv4"), ("tcp6", "ipv6")):
        try:
            lines = (proc / str(pgid) / "net" / table).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            if len(fields) > 9 and fields[3] == "0A" and fields[9] in owners:
                port = int(fields[1].rsplit(":", 1)[1], 16)
                matches.update((port, family, pid) for pid in owners[fields[9]])
    return [{"port": port, "family": family, "pid": pid} for port, family, pid in sorted(matches)]

"""Процессы — абстракция LibOS, не ядра."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable


class ProcState(str, Enum):
    RUNNING = "running"
    SLEEPING = "sleeping"
    ZOMBIE = "zombie"
    EXITED = "exited"


@dataclass
class PCB:
    pid: int
    ppid: int
    name: str
    cmd: str
    uid: str = "user"
    cwd: str = "/"
    state: ProcState = ProcState.RUNNING
    started: float = field(default_factory=time.time)
    exited: float | None = None
    exit_code: int | None = None
    pages: int = 0


class ProcessTable:
    def __init__(self) -> None:
        self._procs: dict[int, PCB] = {}
        self._next = 1

    def spawn(
        self,
        name: str,
        cmd: str,
        ppid: int = 0,
        uid: str = "user",
        cwd: str = "/",
        pages: int = 0,
    ) -> PCB:
        pid = self._next
        self._next += 1
        pcb = PCB(
            pid=pid,
            ppid=ppid,
            name=name,
            cmd=cmd,
            uid=uid,
            cwd=cwd,
            pages=pages,
        )
        self._procs[pid] = pcb
        return pcb

    def get(self, pid: int) -> PCB | None:
        return self._procs.get(pid)

    def kill(self, pid: int) -> PCB:
        pcb = self._procs.get(pid)
        if pcb is None:
            raise ProcessLookupError(f"нет процесса {pid}")
        if pid == 1:
            raise PermissionError("нельзя убить init/shell")
        pcb.state = ProcState.ZOMBIE
        pcb.exited = time.time()
        pcb.exit_code = 9
        return pcb

    def reap(self, pid: int) -> None:
        pcb = self._procs.get(pid)
        if pcb and pcb.state in (ProcState.ZOMBIE, ProcState.EXITED):
            del self._procs[pid]

    def all(self) -> list[PCB]:
        return list(self._procs.values())

    def running(self) -> list[PCB]:
        return [p for p in self._procs.values() if p.state == ProcState.RUNNING]


Program = Callable[[list[str]], int]

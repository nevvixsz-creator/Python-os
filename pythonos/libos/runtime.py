"""Сборка LibOS: связывает экзоядро, ФС, память, процессы и консоль."""

from __future__ import annotations

import json
import os
from pathlib import Path

from pythonos.kernel.exo import ExoKernel
from pythonos.kernel.hardware import Machine
from pythonos.libos.fs import FileSystem
from pythonos.libos.memory import MemoryManager
from pythonos.libos.process import ProcessTable

DISK_IMAGE = Path("disk.img")
BOOT_PAGES = 32  # страницы, заранее выделенные LibOS


class Runtime:
    def __init__(self, exo: ExoKernel, principal: int, image: Path | None = None) -> None:
        self.exo = exo
        self.principal = principal
        self.image = image or DISK_IMAGE
        self.hostname = exo.machine.hostname

        self.console = exo.console_bind(principal)
        self.cpu = exo.cpu_bind(principal)
        self.timer = exo.timer_bind(principal)

        pages = exo.page_alloc(principal, BOOT_PAGES)
        self.mem = MemoryManager(exo, principal, pages)
        self.proc = ProcessTable()
        self.fs = FileSystem(exo, principal)

        init = self.proc.spawn(
            name="init",
            cmd="init",
            ppid=0,
            uid="root",
            cwd="/",
            pages=1,
        )
        self.mem.alloc(init.pid, 1)

        shell = self.proc.spawn(
            name="pysh",
            cmd="pysh",
            ppid=init.pid,
            uid="user",
            cwd="/home/user",
            pages=2,
        )
        self.mem.alloc(shell.pid, 2)
        self.shell_pid = shell.pid

    def con_write(self, text: str) -> None:
        self.exo.console_write(self.console, text)

    def con_read(self, prompt: str = "") -> str:
        return self.exo.console_read(self.console, prompt)

    def con_clear(self) -> None:
        self.exo.console_clear(self.console)

    def cpu_yield(self) -> int:
        return self.exo.cpu_yield(self.cpu)

    def uptime(self) -> float:
        return self.exo.timer_uptime(self.timer)

    def now(self) -> float:
        return self.exo.timer_now(self.timer)

    def mount(self) -> str:
        """Смонтировать ФС. Возвращает 'mounted' или 'formatted'."""
        if self.image.exists():
            self._load_image()
            if self.fs.try_mount():
                self.exo.klog("libos: filesystem mounted from disk.img")
                return "mounted"
        self.fs.format_and_mount()
        self.exo.klog("libos: new filesystem formatted")
        self.save_image()
        return "formatted"

    def sync(self) -> None:
        self.fs.sync()
        self.save_image()
        self.exo.klog("libos: sync complete")

    def save_image(self) -> None:
        disk = self.exo.machine.disk
        used = {}
        for lba, block in enumerate(disk.blocks):
            raw = bytes(block)
            if any(raw):
                used[str(lba)] = raw.hex()
        payload = {
            "magic": "PYEXOIMG1",
            "block_size": disk.block_size,
            "n_blocks": disk.n_blocks,
            "used": used,
        }
        tmp = Path(str(self.image) + ".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, self.image)

    def _load_image(self) -> None:
        try:
            payload = json.loads(self.image.read_text(encoding="utf-8"))
        except Exception:
            return
        if payload.get("magic") != "PYEXOIMG1":
            return
        disk = self.exo.machine.disk
        n = int(payload.get("n_blocks") or disk.n_blocks)
        # полный снимок (старый формат) или только занятые блоки
        if "blocks" in payload:
            blocks = [bytes.fromhex(h) for h in payload.get("blocks", [])]
            disk.restore(blocks)
            restored = len(blocks)
        else:
            snapshot = [b"\x00" * disk.block_size for _ in range(n)]
            used = payload.get("used") or {}
            for k, hx in used.items():
                snapshot[int(k)] = bytes.fromhex(hx)
            disk.restore(snapshot)
            restored = len(used)
        self.exo.klog(f"libos: restored {restored} disk blocks from {self.image}")


def boot_machine(n_pages: int = 128, n_blocks: int = 2048) -> tuple[Machine, ExoKernel, Runtime]:
    machine = Machine(n_pages=n_pages, n_blocks=n_blocks)
    exo = ExoKernel(machine)
    principal = exo.register_libos("ExoLib")
    rt = Runtime(exo, principal)
    return machine, exo, rt

"""
Экзоядро PythonOS.

Философия (MIT Exokernel, Engler/Kaashoek, 1990-е):
  ядро НЕ предоставляет файлы, процессы, сокеты.
  Ядро только:
    1) безопасно мультиплексирует физические ресурсы;
    2) отдаёт их через неподделываемые capability;
    3) позволяет LibOS самой строить абстракции.

Все «системные вызовы» — это проверка токена + обращение к железу.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

from .capability import Capability, CapabilityTable, ResourceType, Rights
from .hardware import BLOCK_SIZE, PAGE_SIZE, Machine


class ExoError(Exception):
    """Любая ошибка экзоядра."""


class CapError(ExoError):
    """Невалидный токен, не тот тип ресурса или нет прав."""


@dataclass
class Principal:
    """Клиент ядра (обычно одна LibOS). Не процесс — процессы делает LibOS."""

    id: int
    name: str
    created: float = field(default_factory=time.time)


class ExoKernel:
    def __init__(self, machine: Machine) -> None:
        self.machine = machine
        self.caps = CapabilityTable()
        self.principals: dict[int, Principal] = {}
        self._next_principal = 1
        self._dmesg: list[tuple[float, str]] = []
        self._booted_at = machine.timer.boot_monotonic
        self.klog("exo: PythonOS exokernel online")
        self.klog(
            f"exo: ram {machine.ram.n_pages} pages × {PAGE_SIZE} B "
            f"({machine.ram.size_bytes // 1024} KiB)"
        )
        self.klog(
            f"exo: disk {machine.disk.n_blocks} blocks × {BLOCK_SIZE} B "
            f"({machine.disk.size_bytes // 1024} KiB)"
        )
        self.klog(f"exo: cpu {machine.cpu.vendor} {machine.cpu.model} @ {machine.cpu.hz} Hz")

    # ── журнал ядра ──────────────────────────────────────────────

    def klog(self, msg: str) -> None:
        ts = time.monotonic() - self._booted_at
        self._dmesg.append((ts, msg))

    def dmesg(self) -> list[tuple[float, str]]:
        return list(self._dmesg)

    # ── principals ───────────────────────────────────────────────

    def register_libos(self, name: str) -> int:
        pid = self._next_principal
        self._next_principal += 1
        self.principals[pid] = Principal(id=pid, name=name)
        self.klog(f"exo: registered libos '{name}' as principal {pid}")
        return pid

    # ── capability checks ────────────────────────────────────────

    def _cap(self, token: str, rtype: ResourceType, need: Rights) -> Capability:
        cap = self.caps.get(token)
        if cap is None:
            raise CapError("недействительная capability")
        if cap.type is not rtype:
            raise CapError(f"ожидался {rtype.value}, получен {cap.type.value}")
        if not cap.has(need):
            raise CapError(f"недостаточно прав: нужно {need.short()}, есть {cap.rights.short()}")
        self.machine.cpu.tick()
        return cap

    def cap_stat(self, token: str) -> Capability:
        cap = self.caps.get(token)
        if cap is None:
            raise CapError("недействительная capability")
        return cap

    def cap_list(self, principal: int) -> list[Capability]:
        return self.caps.by_owner(principal)

    def cap_drop(self, token: str) -> None:
        cap = self.caps.drop(token)
        if cap is None:
            raise CapError("недействительная capability")
        if cap.type is ResourceType.PAGE:
            self.machine.ram.free_page(cap.resource_id)
        elif cap.type is ResourceType.BLOCK:
            self.machine.disk.free_block(cap.resource_id)
        self.klog(f"exo: revoked {cap.type.value} id={cap.resource_id}")

    def cap_grant(self, token: str, new_owner: int) -> None:
        cap = self.caps.get(token)
        if cap is None:
            raise CapError("недействительная capability")
        if not cap.has(Rights.GRANT):
            raise CapError("нет права GRANT")
        if new_owner not in self.principals:
            raise ExoError("нет такого principal")
        self.caps.transfer(token, new_owner)

    # ── страницы ─────────────────────────────────────────────────

    def page_alloc(self, principal: int, n: int = 1) -> list[str]:
        tokens: list[str] = []
        allocated: list[int] = []
        try:
            for _ in range(n):
                pfn = self.machine.ram.alloc()
                allocated.append(pfn)
                cap = self.caps.insert(ResourceType.PAGE, pfn, principal)
                tokens.append(cap.token)
        except MemoryError:
            for pfn in allocated:
                self.machine.ram.free_page(pfn)
            for t in tokens:
                self.caps.drop(t)
            raise ExoError("нет свободных страниц") from None
        self.klog(f"exo: alloc {n} page(s) → principal {principal}")
        return tokens

    def page_read(self, token: str, offset: int, length: int) -> bytes:
        cap = self._cap(token, ResourceType.PAGE, Rights.READ)
        return self.machine.ram.read(cap.resource_id, offset, length)

    def page_write(self, token: str, offset: int, data: bytes) -> None:
        cap = self._cap(token, ResourceType.PAGE, Rights.WRITE)
        self.machine.ram.write(cap.resource_id, offset, data)

    def page_free(self, token: str) -> None:
        self.cap_drop(token)

    # ── блоки диска ──────────────────────────────────────────────

    def block_alloc(self, principal: int, n: int = 1) -> list[str]:
        tokens: list[str] = []
        allocated: list[int] = []
        try:
            for _ in range(n):
                lba = self.machine.disk.alloc()
                allocated.append(lba)
                cap = self.caps.insert(ResourceType.BLOCK, lba, principal)
                tokens.append(cap.token)
        except OSError:
            for lba in allocated:
                self.machine.disk.free_block(lba)
            for t in tokens:
                self.caps.drop(t)
            raise ExoError("диск заполнен") from None
        return tokens

    def block_read(self, token: str) -> bytes:
        cap = self._cap(token, ResourceType.BLOCK, Rights.READ)
        return self.machine.disk.read(cap.resource_id)

    def block_write(self, token: str, data: bytes) -> None:
        cap = self._cap(token, ResourceType.BLOCK, Rights.WRITE)
        self.machine.disk.write(cap.resource_id, data)

    def block_free(self, token: str) -> None:
        self.cap_drop(token)

    def block_bind_existing(self, principal: int, lba: int) -> str:
        """Привязать уже занятый LBA (после restore снимка диска)."""
        self.machine.disk.free.discard(lba)
        cap = self.caps.insert(ResourceType.BLOCK, lba, principal)
        return cap.token

    # ── консоль ──────────────────────────────────────────────────

    def console_bind(self, principal: int) -> str:
        cap = self.caps.insert(ResourceType.CONSOLE, 0, principal)
        self.klog(f"exo: console bound to principal {principal}")
        return cap.token

    def console_write(self, token: str, text: str) -> None:
        self._cap(token, ResourceType.CONSOLE, Rights.WRITE)
        self.machine.console.write(text)

    def console_read(self, token: str, prompt: str = "") -> str:
        self._cap(token, ResourceType.CONSOLE, Rights.READ)
        return self.machine.console.read(prompt)

    def console_clear(self, token: str) -> None:
        self._cap(token, ResourceType.CONSOLE, Rights.WRITE)
        self.machine.console.clear()

    # ── CPU / таймер ─────────────────────────────────────────────

    def cpu_bind(self, principal: int) -> str:
        cap = self.caps.insert(ResourceType.CPU, 0, principal)
        return cap.token

    def cpu_yield(self, token: str) -> int:
        self._cap(token, ResourceType.CPU, Rights.EXEC)
        return self.machine.cpu.tick(1)

    def cpu_ticks(self, token: str) -> int:
        self._cap(token, ResourceType.CPU, Rights.READ)
        return self.machine.cpu.ticks

    def timer_bind(self, principal: int) -> str:
        cap = self.caps.insert(ResourceType.TIMER, 0, principal)
        return cap.token

    def timer_uptime(self, token: str) -> float:
        self._cap(token, ResourceType.TIMER, Rights.READ)
        return self.machine.timer.uptime()

    def timer_now(self, token: str) -> float:
        self._cap(token, ResourceType.TIMER, Rights.READ)
        return self.machine.timer.now()

    # ── сводка ресурсов ──────────────────────────────────────────

    def resource_map(self) -> dict:
        ram = self.machine.ram
        disk = self.machine.disk
        return {
            "ram_pages_total": ram.n_pages,
            "ram_pages_free": len(ram.free),
            "ram_page_size": ram.page_size,
            "disk_blocks_total": disk.n_blocks,
            "disk_blocks_free": len(disk.free),
            "disk_block_size": disk.block_size,
            "cpu_ticks": self.machine.cpu.ticks,
            "capabilities": len(self.caps),
            "principals": len(self.principals),
            "uptime": self.machine.timer.uptime(),
        }


Syscall = Callable[..., object]

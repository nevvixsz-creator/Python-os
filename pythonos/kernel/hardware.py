"""
Симулированное железо.

Только экзоядро имеет право обращаться к этим объектам напрямую.
LibOS и приложения видят ресурсы исключительно через capability.
"""

from __future__ import annotations

import sys
import time
from typing import TextIO


PAGE_SIZE = 4096
BLOCK_SIZE = 512
DEFAULT_PAGES = 128  # 512 KiB RAM
DEFAULT_BLOCKS = 2048  # 1 MiB disk


class CPU:
    """Простейший CPU: счётчик тиков и идентификатор."""

    def __init__(self, hz: int = 100) -> None:
        self.hz = hz
        self.ticks = 0
        self.vendor = "PyEMU"
        self.model = "ExoCore-1"

    def tick(self, n: int = 1) -> int:
        self.ticks += n
        return self.ticks


class PhysicalMemory:
    """Физическая память — массив страниц фиксированного размера."""

    def __init__(self, n_pages: int = DEFAULT_PAGES, page_size: int = PAGE_SIZE) -> None:
        self.page_size = page_size
        self.pages = [bytearray(page_size) for _ in range(n_pages)]
        self.free = set(range(n_pages))

    @property
    def n_pages(self) -> int:
        return len(self.pages)

    @property
    def size_bytes(self) -> int:
        return self.n_pages * self.page_size

    def alloc(self) -> int:
        if not self.free:
            raise MemoryError("out of physical pages")
        pfn = min(self.free)
        self.free.remove(pfn)
        return pfn

    def free_page(self, pfn: int) -> None:
        if pfn < 0 or pfn >= self.n_pages:
            raise IndexError("bad PFN")
        self.pages[pfn][:] = b"\x00" * self.page_size
        self.free.add(pfn)

    def read(self, pfn: int, offset: int, length: int) -> bytes:
        page = self.pages[pfn]
        return bytes(page[offset : offset + length])

    def write(self, pfn: int, offset: int, data: bytes) -> None:
        page = self.pages[pfn]
        end = offset + len(data)
        if offset < 0 or end > self.page_size:
            raise ValueError("page write out of range")
        page[offset:end] = data


class Disk:
    """Блочное устройство. Данные живут в RAM; ядро может сбросить их на host-диск."""

    def __init__(self, n_blocks: int = DEFAULT_BLOCKS, block_size: int = BLOCK_SIZE) -> None:
        self.block_size = block_size
        self.blocks = [bytearray(block_size) for _ in range(n_blocks)]
        self.free = set(range(n_blocks))

    @property
    def n_blocks(self) -> int:
        return len(self.blocks)

    @property
    def size_bytes(self) -> int:
        return self.n_blocks * self.block_size

    def alloc(self) -> int:
        if not self.free:
            raise OSError("disk full")
        lba = min(self.free)
        self.free.remove(lba)
        return lba

    def free_block(self, lba: int) -> None:
        if lba < 0 or lba >= self.n_blocks:
            raise IndexError("bad LBA")
        self.blocks[lba][:] = b"\x00" * self.block_size
        self.free.add(lba)

    def read(self, lba: int) -> bytes:
        return bytes(self.blocks[lba])

    def write(self, lba: int, data: bytes) -> None:
        if len(data) > self.block_size:
            raise ValueError("block too large")
        block = self.blocks[lba]
        block[:] = b"\x00" * self.block_size
        block[: len(data)] = data

    def snapshot(self) -> list[bytes]:
        return [bytes(b) for b in self.blocks]

    def restore(self, snapshot: list[bytes]) -> None:
        self.free = set(range(self.n_blocks))
        for i, data in enumerate(snapshot):
            if i >= self.n_blocks:
                break
            self.blocks[i][:] = b"\x00" * self.block_size
            chunk = data[: self.block_size]
            self.blocks[i][: len(chunk)] = chunk
            if any(chunk):
                self.free.discard(i)


class ConsoleDevice:
    """Консоль: stdin/stdout хоста, как UART для этой машины."""

    def __init__(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        self.stdin = stdin or sys.stdin
        self.stdout = stdout or sys.stdout

    def write(self, text: str) -> None:
        self.stdout.write(text)
        self.stdout.flush()

    def read(self, prompt: str = "") -> str:
        return input(prompt)

    def clear(self) -> None:
        self.stdout.write("\033[2J\033[H")
        self.stdout.flush()


class Timer:
    def __init__(self) -> None:
        self.boot_monotonic = time.monotonic()
        self.boot_wall = time.time()

    def uptime(self) -> float:
        return time.monotonic() - self.boot_monotonic

    def now(self) -> float:
        return time.time()


class Machine:
    """Стойка: CPU + RAM + диск + консоль + таймер."""

    def __init__(
        self,
        n_pages: int = DEFAULT_PAGES,
        n_blocks: int = DEFAULT_BLOCKS,
    ) -> None:
        self.cpu = CPU()
        self.ram = PhysicalMemory(n_pages=n_pages)
        self.disk = Disk(n_blocks=n_blocks)
        self.console = ConsoleDevice()
        self.timer = Timer()
        self.hostname = "pythonos"

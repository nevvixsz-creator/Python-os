"""Аллокатор страниц LibOS. Физические страницы получены от экзоядра."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pythonos.kernel.hardware import PAGE_SIZE

if TYPE_CHECKING:
    from pythonos.kernel.exo import ExoKernel


class MemoryManager:
    def __init__(self, exo: ExoKernel, principal: int, pool: list[str]) -> None:
        self.exo = exo
        self.principal = principal
        self.free: list[str] = list(pool)
        self.used: dict[int, list[str]] = {}  # pid -> tokens
        self.page_size = PAGE_SIZE

    def alloc(self, pid: int, n: int = 1) -> list[str]:
        if n > len(self.free):
            extra = n - len(self.free)
            try:
                self.free.extend(self.exo.page_alloc(self.principal, extra))
            except Exception as exc:
                raise MemoryError(f"не удалось выделить {n} стр.: {exc}") from exc
        got = [self.free.pop() for _ in range(n)]
        self.used.setdefault(pid, []).extend(got)
        return got

    def release_pid(self, pid: int) -> int:
        tokens = self.used.pop(pid, [])
        self.free.extend(tokens)
        return len(tokens)

    def stats(self) -> dict:
        used_pages = sum(len(v) for v in self.used.values())
        total = used_pages + len(self.free)
        return {
            "page_size": self.page_size,
            "total": total,
            "used": used_pages,
            "free": len(self.free),
            "bytes_total": total * self.page_size,
            "bytes_used": used_pages * self.page_size,
            "bytes_free": len(self.free) * self.page_size,
        }

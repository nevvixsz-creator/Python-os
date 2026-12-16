"""
Неподделываемые capability — единственный способ доступа к железу.

Экзоядро не знает, что такое «файл» или «процесс». Оно выдаёт токены
на страницы, блоки диска, консоль и CPU. LibOS строит абстракции сама.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from enum import Enum, Flag, auto
from typing import Iterable


class ResourceType(Enum):
    PAGE = "page"
    BLOCK = "block"
    CONSOLE = "console"
    CPU = "cpu"
    TIMER = "timer"


class Rights(Flag):
    READ = auto()
    WRITE = auto()
    EXEC = auto()
    GRANT = auto()  # право передавать/делить capability

    @classmethod
    def ALL(cls) -> Rights:
        return cls.READ | cls.WRITE | cls.EXEC | cls.GRANT

    def short(self) -> str:
        mapping = [
            (Rights.READ, "r"),
            (Rights.WRITE, "w"),
            (Rights.EXEC, "x"),
            (Rights.GRANT, "g"),
        ]
        return "".join(ch if self & bit else "-" for bit, ch in mapping)


def _new_token() -> str:
    return secrets.token_hex(16)


@dataclass
class Capability:
    """Неподделываемый токен на физический ресурс."""

    token: str
    type: ResourceType
    resource_id: int
    rights: Rights
    owner: int  # libos / principal id
    sealed: bool = False
    meta: dict = field(default_factory=dict)

    def has(self, need: Rights) -> bool:
        return (self.rights & need) == need

    def summary(self) -> str:
        return (
            f"cap:{self.token[:8]}…  {self.type.value:7} "
            f"id={self.resource_id:<5} {self.rights.short()}  owner={self.owner}"
        )


class CapabilityTable:
    """Ядерная таблица capability. Токены не угадываются снаружи."""

    def __init__(self) -> None:
        self._caps: dict[str, Capability] = {}

    def insert(
        self,
        rtype: ResourceType,
        resource_id: int,
        owner: int,
        rights: Rights | None = None,
        **meta,
    ) -> Capability:
        cap = Capability(
            token=_new_token(),
            type=rtype,
            resource_id=resource_id,
            rights=rights if rights is not None else Rights.ALL(),
            owner=owner,
            meta=meta,
        )
        self._caps[cap.token] = cap
        return cap

    def get(self, token: str) -> Capability | None:
        return self._caps.get(token)

    def drop(self, token: str) -> Capability | None:
        return self._caps.pop(token, None)

    def by_owner(self, owner: int) -> list[Capability]:
        return [c for c in self._caps.values() if c.owner == owner]

    def by_type(self, rtype: ResourceType, owner: int | None = None) -> list[Capability]:
        out = []
        for c in self._caps.values():
            if c.type is rtype and (owner is None or c.owner == owner):
                out.append(c)
        return out

    def transfer(self, token: str, new_owner: int) -> Capability:
        cap = self._caps[token]
        cap.owner = new_owner
        return cap

    def all(self) -> Iterable[Capability]:
        return self._caps.values()

    def __len__(self) -> int:
        return len(self._caps)

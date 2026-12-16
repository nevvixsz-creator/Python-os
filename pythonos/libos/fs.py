"""
Простая inode-ФС поверх блочных capability экзоядра.

Ядро отдаёт сырые блоки. Здесь — каталоги, файлы, пути, persist на диск.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterator

from pythonos.kernel.hardware import BLOCK_SIZE

if TYPE_CHECKING:
    from pythonos.kernel.exo import ExoKernel

META_BLOCKS = 64  # первые блоки — метаданные ФС
FS_MAGIC = "PYEXO1"


class FSError(Exception):
    pass


@dataclass
class Inode:
    ino: int
    type: str  # "file" | "dir"
    name: str
    parent: int
    mode: int = 0o644
    uid: str = "user"
    size: int = 0
    ctime: float = field(default_factory=time.time)
    mtime: float = field(default_factory=time.time)
    children: dict[str, int] = field(default_factory=dict)
    blocks: list[int] = field(default_factory=list)  # LBA

    def to_dict(self) -> dict:
        return {
            "ino": self.ino,
            "type": self.type,
            "name": self.name,
            "parent": self.parent,
            "mode": self.mode,
            "uid": self.uid,
            "size": self.size,
            "ctime": self.ctime,
            "mtime": self.mtime,
            "children": self.children,
            "blocks": self.blocks,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Inode:
        return cls(
            ino=d["ino"],
            type=d["type"],
            name=d["name"],
            parent=d["parent"],
            mode=d.get("mode", 0o644),
            uid=d.get("uid", "user"),
            size=d.get("size", 0),
            ctime=d.get("ctime", time.time()),
            mtime=d.get("mtime", time.time()),
            children=dict(d.get("children") or {}),
            blocks=list(d.get("blocks") or []),
        )


class FileSystem:
    def __init__(self, exo: ExoKernel, principal: int) -> None:
        self.exo = exo
        self.principal = principal
        # lba -> token
        self.block_caps: dict[int, str] = {}
        self.inodes: dict[int, Inode] = {}
        self.root_ino = 1
        self.next_ino = 2
        self._dirty = False

    # ── низкий уровень блоков ────────────────────────────────────

    def _ensure_block(self, lba: int) -> str:
        tok = self.block_caps.get(lba)
        if tok:
            return tok
        tok = self.exo.block_bind_existing(self.principal, lba)
        self.block_caps[lba] = tok
        return tok

    def _alloc_data_block(self) -> int:
        tok = self.exo.block_alloc(self.principal, 1)[0]
        cap = self.exo.cap_stat(tok)
        lba = cap.resource_id
        self.block_caps[lba] = tok
        self._dirty = True
        return lba

    def _read_lba(self, lba: int) -> bytes:
        return self.exo.block_read(self._ensure_block(lba))

    def _write_lba(self, lba: int, data: bytes) -> None:
        self.exo.block_write(self._ensure_block(lba), data)
        self._dirty = True

    def _free_lba(self, lba: int) -> None:
        tok = self.block_caps.pop(lba, None)
        if tok:
            try:
                self.exo.block_free(tok)
            except Exception:
                pass
        self._dirty = True

    # ── монтирование / persist ───────────────────────────────────

    def format_and_mount(self) -> None:
        """Новая ФС: корневой каталог + стандартное дерево."""
        for lba in range(META_BLOCKS):
            self._ensure_block(lba)
        now = time.time()
        root = Inode(
            ino=1,
            type="dir",
            name="/",
            parent=1,
            mode=0o755,
            uid="root",
            ctime=now,
            mtime=now,
        )
        self.inodes = {1: root}
        self.next_ino = 2
        self._seed()
        self.sync()

    def try_mount(self) -> bool:
        """Прочитать суперблок. False — диск пустой/битый."""
        try:
            tok = self.exo.block_bind_existing(self.principal, 0)
            self.block_caps[0] = tok
            raw = self.exo.block_read(tok)
        except Exception:
            return False
        if not raw.startswith(FS_MAGIC.encode("ascii")):
            return False
        try:
            length = int.from_bytes(raw[8:12], "little")
            if length <= 0 or length > (META_BLOCKS - 1) * BLOCK_SIZE:
                return False
        except Exception:
            return False
        blob = bytearray()
        remaining = length
        block_i = 1
        while remaining > 0:
            tok = self.exo.block_bind_existing(self.principal, block_i)
            self.block_caps[block_i] = tok
            chunk = self.exo.block_read(tok)
            take = min(BLOCK_SIZE, remaining)
            blob.extend(chunk[:take])
            remaining -= take
            block_i += 1
            if block_i >= META_BLOCKS:
                break
        try:
            meta = json.loads(blob.decode("utf-8"))
        except Exception:
            return False
        self.next_ino = int(meta.get("next_ino", 2))
        self.inodes = {int(k): Inode.from_dict(v) for k, v in meta.get("inodes", {}).items()}
        used = set()
        for node in self.inodes.values():
            used.update(node.blocks)
        for lba in used:
            if lba not in self.block_caps:
                self.block_caps[lba] = self.exo.block_bind_existing(self.principal, lba)
        for lba in range(1, META_BLOCKS):
            if lba not in self.block_caps:
                self.block_caps[lba] = self.exo.block_bind_existing(self.principal, lba)
        if 1 not in self.inodes:
            return False
        self._dirty = False
        return True

    def sync(self) -> None:
        meta = {
            "magic": FS_MAGIC,
            "next_ino": self.next_ino,
            "inodes": {str(k): v.to_dict() for k, v in self.inodes.items()},
        }
        blob = json.dumps(meta, ensure_ascii=False).encode("utf-8")
        if len(blob) > (META_BLOCKS - 1) * BLOCK_SIZE:
            raise FSError("метаданные ФС слишком большие")
        # 16-байтовый заголовок: magic[8] + length[4] + version[4]
        header = (
            FS_MAGIC.encode("ascii").ljust(8, b"\x00")
            + len(blob).to_bytes(4, "little")
            + (1).to_bytes(4, "little")
        )
        header = header.ljust(BLOCK_SIZE, b"\x00")
        self._write_lba(0, header)
        offset = 0
        for i in range(1, META_BLOCKS):
            chunk = blob[offset : offset + BLOCK_SIZE]
            self._write_lba(i, chunk)
            offset += BLOCK_SIZE
        self._dirty = False

    def _seed(self) -> None:
        self.mkdir("/bin")
        self.mkdir("/etc")
        self.mkdir("/home")
        self.mkdir("/home/user")
        self.mkdir("/tmp")
        self.mkdir("/var")
        self.mkdir("/var/log")
        self.mkdir("/usr")
        self.mkdir("/usr/share")
        self.write(
            "/etc/hostname",
            "pythonos\n",
        )
        self.write(
            "/etc/motd",
            "Добро пожаловать в PythonOS.\n"
            "Экзоядро отдаёт железо через capability; LibOS строит файлы и процессы.\n"
            "Введите help, чтобы увидеть команды.\n",
        )
        self.write(
            "/home/user/welcome.txt",
            "Привет!\n\n"
            "Это домашняя папка пользователя user.\n"
            "Попробуйте: ls, cat /etc/motd, neofetch, dmesg, caps, mem, ps.\n",
        )
        self.write(
            "/README.txt",
            "PythonOS 1.0 — экзоядро на чистом Python.\n\n"
            "Архитектура:\n"
            "  hardware  →  exokernel (capability)  →  libOS (vfs, proc, mem)  →  shell\n\n"
            "Ядро не знает, что такое файл. Оно знает страницы, блоки, консоль и CPU.\n",
        )
        self.write(
            "/usr/share/fortune.txt",
            "Экзоядро: уничтожить все абстракции ОС. — Dawson Engler\n"
            "%\n"
            "There is no files. Only blocks we pretend are files.\n"
            "%\n"
            "rm -rf / на этой машине вежливо откажется.\n"
            "%\n"
            "Capability — это не права UNIX. Это неподделываемый ключ от железа.\n"
            "%\n"
            "LibOS может реализовать свою ФС. Эта — просто одна из них.\n",
        )
        self.write("/var/log/boot.log", "")

    # ── пути ─────────────────────────────────────────────────────

    def normalize(self, path: str, cwd: str = "/") -> str:
        if not path:
            path = cwd
        if not path.startswith("/"):
            path = cwd.rstrip("/") + "/" + path
        parts: list[str] = []
        for p in path.split("/"):
            if p in ("", "."):
                continue
            if p == "..":
                if parts:
                    parts.pop()
                continue
            parts.append(p)
        return "/" + "/".join(parts)

    def _walk(self, path: str, cwd: str = "/") -> Inode:
        path = self.normalize(path, cwd)
        node = self.inodes[self.root_ino]
        if path == "/":
            return node
        for part in path.strip("/").split("/"):
            if node.type != "dir":
                raise FSError(f"не каталог: {node.name}")
            ino = node.children.get(part)
            if ino is None or ino not in self.inodes:
                raise FileNotFoundError(path)
            node = self.inodes[ino]
        return node

    def exists(self, path: str, cwd: str = "/") -> bool:
        try:
            self._walk(path, cwd)
            return True
        except (FileNotFoundError, FSError):
            return False

    def stat(self, path: str, cwd: str = "/") -> Inode:
        return self._walk(path, cwd)

    def listdir(self, path: str, cwd: str = "/") -> list[Inode]:
        node = self._walk(path, cwd)
        if node.type != "dir":
            raise FSError(f"не каталог: {path}")
        return [self.inodes[i] for i in node.children.values() if i in self.inodes]

    def dirname(self, path: str) -> str:
        path = self.normalize(path)
        if path == "/":
            return "/"
        return path.rsplit("/", 1)[0] or "/"

    def basename(self, path: str) -> str:
        path = self.normalize(path)
        if path == "/":
            return "/"
        return path.rsplit("/", 1)[-1]

    def _parent_and_name(self, path: str, cwd: str = "/") -> tuple[Inode, str, str]:
        path = self.normalize(path, cwd)
        if path == "/":
            raise FSError("операция недопустима для /")
        parent_path = self.dirname(path)
        name = self.basename(path)
        parent = self._walk(parent_path, "/")
        if parent.type != "dir":
            raise FSError("родитель не каталог")
        return parent, name, path

    def mkdir(self, path: str, cwd: str = "/", uid: str = "user") -> Inode:
        parent, name, full = self._parent_and_name(path, cwd)
        if name in parent.children:
            raise FSError(f"уже существует: {full}")
        ino = self.next_ino
        self.next_ino += 1
        node = Inode(
            ino=ino,
            type="dir",
            name=name,
            parent=parent.ino,
            mode=0o755,
            uid=uid,
        )
        self.inodes[ino] = node
        parent.children[name] = ino
        parent.mtime = time.time()
        self._dirty = True
        return node

    def touch(self, path: str, cwd: str = "/", uid: str = "user") -> Inode:
        if self.exists(path, cwd):
            node = self._walk(path, cwd)
            node.mtime = time.time()
            self._dirty = True
            return node
        return self._create_file(path, b"", cwd, uid)

    def _create_file(self, path: str, data: bytes, cwd: str, uid: str) -> Inode:
        parent, name, full = self._parent_and_name(path, cwd)
        if name in parent.children:
            node = self.inodes[parent.children[name]]
            if node.type != "file":
                raise FSError(f"это каталог: {full}")
            self._rewrite(node, data)
            return node
        ino = self.next_ino
        self.next_ino += 1
        node = Inode(
            ino=ino,
            type="file",
            name=name,
            parent=parent.ino,
            mode=0o644,
            uid=uid,
        )
        self.inodes[ino] = node
        parent.children[name] = ino
        parent.mtime = time.time()
        self._rewrite(node, data)
        return node

    def write(self, path: str, data: str | bytes, cwd: str = "/", uid: str = "user") -> Inode:
        raw = data.encode("utf-8") if isinstance(data, str) else data
        if self.exists(path, cwd):
            node = self._walk(path, cwd)
            if node.type != "file":
                raise FSError(f"это каталог: {path}")
            self._rewrite(node, raw)
            return node
        return self._create_file(path, raw, cwd, uid)

    def append(self, path: str, data: str | bytes, cwd: str = "/") -> Inode:
        extra = data.encode("utf-8") if isinstance(data, str) else data
        if not self.exists(path, cwd):
            return self.write(path, extra, cwd)
        node = self._walk(path, cwd)
        current = self.read_bytes(path, cwd)
        self._rewrite(node, current + extra)
        return node

    def _rewrite(self, node: Inode, data: bytes) -> None:
        for lba in node.blocks:
            self._free_lba(lba)
        node.blocks = []
        offset = 0
        while offset < len(data) or not node.blocks and len(data) == 0:
            if len(data) == 0:
                break
            lba = self._alloc_data_block()
            chunk = data[offset : offset + BLOCK_SIZE]
            self._write_lba(lba, chunk)
            node.blocks.append(lba)
            offset += BLOCK_SIZE
        node.size = len(data)
        node.mtime = time.time()
        self._dirty = True

    def read_bytes(self, path: str, cwd: str = "/") -> bytes:
        node = self._walk(path, cwd)
        if node.type != "file":
            raise FSError(f"это каталог: {path}")
        buf = bytearray()
        for lba in node.blocks:
            buf.extend(self._read_lba(lba))
        return bytes(buf[: node.size])

    def read_text(self, path: str, cwd: str = "/") -> str:
        return self.read_bytes(path, cwd).decode("utf-8", errors="replace")

    def remove(self, path: str, cwd: str = "/", recursive: bool = False) -> None:
        parent, name, full = self._parent_and_name(path, cwd)
        ino = parent.children.get(name)
        if ino is None:
            raise FileNotFoundError(full)
        node = self.inodes[ino]
        if node.type == "dir":
            if node.children and not recursive:
                raise FSError(f"каталог не пуст: {full}")
            if recursive:
                for child in list(node.children):
                    self.remove(full.rstrip("/") + "/" + child, "/", recursive=True)
            del parent.children[name]
            del self.inodes[ino]
        else:
            for lba in node.blocks:
                self._free_lba(lba)
            del parent.children[name]
            del self.inodes[ino]
        parent.mtime = time.time()
        self._dirty = True

    def rename(self, src: str, dst: str, cwd: str = "/") -> None:
        src_node = self._walk(src, cwd)
        src_full = self.normalize(src, cwd)
        dst_full = self.normalize(dst, cwd)
        if self.exists(dst_full, "/"):
            raise FSError(f"уже существует: {dst_full}")
        sp, sname, _ = self._parent_and_name(src_full, "/")
        dp, dname, _ = self._parent_and_name(dst_full, "/")
        del sp.children[sname]
        src_node.name = dname
        src_node.parent = dp.ino
        dp.children[dname] = src_node.ino
        sp.mtime = dp.mtime = time.time()
        self._dirty = True

    def copy_file(self, src: str, dst: str, cwd: str = "/") -> None:
        data = self.read_bytes(src, cwd)
        self.write(dst, data, cwd)

    def tree(self, path: str = "/", cwd: str = "/", prefix: str = "") -> Iterator[str]:
        node = self._walk(path, cwd)
        if node.type != "dir":
            yield node.name
            return
        entries = sorted(self.listdir(path, cwd), key=lambda n: (n.type != "dir", n.name))
        for i, child in enumerate(entries):
            last = i == len(entries) - 1
            branch = "└── " if last else "├── "
            yield prefix + branch + child.name + ("/" if child.type == "dir" else "")
            if child.type == "dir":
                ext = "    " if last else "│   "
                child_path = self.normalize(path, cwd)
                if child_path == "/":
                    nxt = "/" + child.name
                else:
                    nxt = child_path.rstrip("/") + "/" + child.name
                yield from self.tree(nxt, "/", prefix + ext)

    def df(self) -> dict:
        data_blocks = sum(len(n.blocks) for n in self.inodes.values())
        disk = self.exo.machine.disk
        return {
            "block_size": BLOCK_SIZE,
            "total_blocks": disk.n_blocks,
            "meta_blocks": META_BLOCKS,
            "data_blocks_used": data_blocks,
            "free_blocks": len(disk.free),
            "inodes": len(self.inodes),
        }

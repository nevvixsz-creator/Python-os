"""Интерактивный шелл PythonOS — пользовательская сторона LibOS."""

from __future__ import annotations

import calendar
import random
import shlex
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, TYPE_CHECKING

from pythonos import __version__
from pythonos.kernel.hardware import BLOCK_SIZE, PAGE_SIZE
from pythonos.libos.ansi import C, paint
from pythonos.libos.fs import FSError
from pythonos.libos.process import ProcState

if TYPE_CHECKING:
    from pythonos.libos.runtime import Runtime

CommandFn = Callable[["Shell", list[str]], int]


@dataclass
class Command:
    name: str
    fn: CommandFn
    help: str
    usage: str = ""
    aliases: tuple[str, ...] = ()


def cmd(name: str, help: str, usage: str = "", aliases: tuple[str, ...] = ()):
    def deco(fn: CommandFn) -> CommandFn:
        fn._cmd_meta = (name, help, usage, aliases)  # type: ignore[attr-defined]
        return fn

    return deco


class Shell:
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self.user = "user"
        self.cwd = "/home/user"
        self.history: list[str] = []
        self.running = True
        self.exit_code = 0
        self.commands: dict[str, Command] = {}
        self._register()
        self._setup_readline()

    # ── IO через capability консоли ──────────────────────────────

    def write(self, text: str = "") -> None:
        self.rt.con_write(text)

    def writeln(self, text: str = "") -> None:
        self.rt.con_write(text + "\n")

    def read(self, prompt: str = "") -> str:
        return self.rt.con_read(prompt)

    def err(self, text: str) -> None:
        self.writeln(paint(text, C.RED))

    def ok(self, text: str) -> None:
        self.writeln(paint(text, C.GREEN))

    def info(self, text: str) -> None:
        self.writeln(paint(text, C.CYAN))

    # ── регистрация команд ───────────────────────────────────────

    def _register(self) -> None:
        for name in dir(self):
            attr = getattr(self, name)
            meta = getattr(attr, "_cmd_meta", None)
            if not meta:
                continue
            cname, help_, usage, aliases = meta
            command = Command(cname, attr, help_, usage, aliases)
            self.commands[cname] = command
            for a in aliases:
                self.commands[a] = command

    def _setup_readline(self) -> None:
        try:
            import readline
        except ImportError:
            return

        cmds = sorted({c.name for c in self.commands.values()})

        def complete(text: str, state: int) -> str | None:
            buf = readline.get_line_buffer()
            parts = buf.split()
            if not parts or (len(parts) == 1 and not buf.endswith(" ")):
                opts = [c for c in cmds if c.startswith(text)]
            else:
                opts = self._complete_path(text)
            try:
                return opts[state]
            except IndexError:
                return None

        readline.set_completer(complete)
        readline.set_completer_delims(" \t\n")
        try:
            readline.parse_and_bind("tab: complete")
        except Exception:
            pass

    def _complete_path(self, text: str) -> list[str]:
        if not text:
            prefix, partial = self.cwd, ""
        elif text.startswith("/"):
            if text.endswith("/"):
                prefix, partial = text, ""
            else:
                prefix, partial = text.rsplit("/", 1)
                prefix = prefix or "/"
        else:
            if "/" in text:
                rel, partial = text.rsplit("/", 1)
                prefix = self.rt.fs.normalize(rel, self.cwd)
            else:
                prefix, partial = self.cwd, text
        try:
            entries = self.rt.fs.listdir(prefix if prefix else "/", "/")
        except Exception:
            return []
        out = []
        for n in entries:
            if not n.name.startswith(partial):
                continue
            suffix = "/" if n.type == "dir" else ""
            if text.startswith("/"):
                base = (prefix.rstrip("/") + "/" + n.name) if prefix != "/" else "/" + n.name
                out.append(base + suffix)
            elif "/" in text:
                rel = text.rsplit("/", 1)[0]
                out.append(rel + "/" + n.name + suffix)
            else:
                out.append(n.name + suffix)
        return out

    def prompt(self) -> str:
        host = self.rt.hostname
        path = self.cwd
        home = f"/home/{self.user}"
        if path == home:
            shown = "~"
        elif path.startswith(home + "/"):
            shown = "~" + path[len(home) :]
        else:
            shown = path
        user = paint(self.user, C.BRIGHT_GREEN, C.BOLD)
        at = paint("@", C.BRIGHT_GREEN)
        hst = paint(host, C.BRIGHT_GREEN, C.BOLD)
        colon = paint(":", C.WHITE)
        loc = paint(shown, C.BRIGHT_BLUE, C.BOLD)
        sig = paint(" $ ", C.BOLD)
        return f"{user}{at}{hst}{colon}{loc}{sig}"

    # ── главный цикл ─────────────────────────────────────────────

    def repl(self) -> int:
        self._motd()
        while self.running:
            try:
                line = self.read(self.prompt())
            except EOFError:
                self.writeln()
                break
            except KeyboardInterrupt:
                self.writeln("^C")
                continue
            line = line.strip()
            if not line:
                continue
            self.history.append(line)
            self.rt.cpu_yield()
            try:
                self.exit_code = self.dispatch(line)
            except KeyboardInterrupt:
                self.writeln("^C")
                self.exit_code = 130
            except Exception as exc:
                self.err(f"ошибка: {exc}")
                self.exit_code = 1
        return self.exit_code

    def dispatch(self, line: str) -> int:
        try:
            parts = shlex.split(line)
        except ValueError as exc:
            self.err(f"синтаксис: {exc}")
            return 2
        if not parts:
            return 0
        parts, redir_mode, redir_path = self._extract_redir(parts)
        if not parts:
            return 0
        name, args = parts[0], parts[1:]
        command = self.commands.get(name)
        if command is None:
            self.err(f"команда не найдена: {name}. help — список команд.")
            return 127
        if redir_path is None:
            return command.fn(args)
        buf: list[str] = []
        orig_write, orig_writeln = self.write, self.writeln
        self.write = buf.append  # type: ignore[assignment]
        self.writeln = lambda t="": buf.append(t + "\n")  # type: ignore[assignment]
        try:
            rc = command.fn(args)
        finally:
            self.write, self.writeln = orig_write, orig_writeln
        data = "".join(buf)
        try:
            if redir_mode == "a" and self.rt.fs.exists(redir_path, self.cwd):
                self.rt.fs.append(redir_path, data, self.cwd)
            else:
                self.rt.fs.write(redir_path, data, self.cwd, uid=self.user)
        except (FSError, FileNotFoundError) as e:
            self.err(str(e))
            return 1
        return rc

    @staticmethod
    def _extract_redir(parts: list[str]) -> tuple[list[str], str | None, str | None]:
        out: list[str] = []
        mode: str | None = None
        path: str | None = None
        i = 0
        while i < len(parts):
            tok = parts[i]
            if tok in (">", ">>") and i + 1 < len(parts):
                mode = "w" if tok == ">" else "a"
                path = parts[i + 1]
                i += 2
                continue
            if tok.startswith(">>") and len(tok) > 2:
                mode, path = "a", tok[2:]
            elif tok.startswith(">") and not tok.startswith(">>") and len(tok) > 1:
                mode, path = "w", tok[1:]
            else:
                out.append(tok)
            i += 1
        return out, mode, path

    def _motd(self) -> None:
        try:
            motd = self.rt.fs.read_text("/etc/motd")
        except Exception:
            motd = ""
        if motd.strip():
            self.write(paint(motd.rstrip() + "\n", C.YELLOW))

    # ── команды ──────────────────────────────────────────────────

    @cmd("help", "Список команд или справка по одной", "help [команда]", ("?", "ман"))
    def cmd_help(self, args: list[str]) -> int:
        if args:
            c = self.commands.get(args[0])
            if not c:
                self.err(f"нет такой команды: {args[0]}")
                return 1
            self.writeln(f"{paint(c.name, C.BOLD, C.CYAN)}  —  {c.help}")
            if c.usage:
                self.writeln(f"  использование: {c.usage}")
            if c.aliases:
                self.writeln(f"  синонимы: {', '.join(c.aliases)}")
            return 0
        self.writeln(paint("Команды PythonOS", C.BOLD, C.CYAN))
        seen: set[str] = set()
        rows = []
        for c in self.commands.values():
            if c.name in seen:
                continue
            seen.add(c.name)
            rows.append((c.name, c.help))
        rows.sort()
        width = max(len(n) for n, _ in rows)
        for name, help_ in rows:
            self.writeln(f"  {paint(name.ljust(width), C.GREEN)}  {help_}")
        return 0

    @cmd("clear", "Очистить экран", aliases=("cls",))
    def cmd_clear(self, args: list[str]) -> int:
        self.rt.con_clear()
        return 0

    @cmd("echo", "Напечатать аргументы", "echo [текст...]")
    def cmd_echo(self, args: list[str]) -> int:
        self.writeln(" ".join(args))
        return 0

    @cmd("pwd", "Текущий каталог")
    def cmd_pwd(self, args: list[str]) -> int:
        self.writeln(self.cwd)
        return 0

    @cmd("cd", "Сменить каталог", "cd [путь]")
    def cmd_cd(self, args: list[str]) -> int:
        path = args[0] if args else f"/home/{self.user}"
        try:
            node = self.rt.fs.stat(path, self.cwd)
        except FileNotFoundError:
            self.err(f"нет такого пути: {path}")
            return 1
        except FSError as e:
            self.err(str(e))
            return 1
        if node.type != "dir":
            self.err(f"не каталог: {path}")
            return 1
        self.cwd = self.rt.fs.normalize(path, self.cwd)
        pcb = self.rt.proc.get(self.rt.shell_pid)
        if pcb:
            pcb.cwd = self.cwd
        return 0

    @cmd("ls", "Содержимое каталога", "ls [-l] [путь]", ("dir",))
    def cmd_ls(self, args: list[str]) -> int:
        long = False
        paths = []
        for a in args:
            if a in ("-l", "--long"):
                long = True
            elif a.startswith("-"):
                if "l" in a:
                    long = True
            else:
                paths.append(a)
        if not paths:
            paths = [self.cwd]
        rc = 0
        for i, path in enumerate(paths):
            try:
                node = self.rt.fs.stat(path, self.cwd)
            except FileNotFoundError:
                self.err(f"ls: {path}: нет такого файла")
                rc = 1
                continue
            if len(paths) > 1:
                self.writeln(f"{path}:")
            if node.type == "file":
                entries = [node]
            else:
                entries = sorted(
                    self.rt.fs.listdir(path, self.cwd),
                    key=lambda n: (n.type != "dir", n.name.lower()),
                )
            if not long:
                parts = []
                for n in entries:
                    if n.type == "dir":
                        parts.append(paint(n.name + "/", C.BRIGHT_BLUE, C.BOLD))
                    else:
                        parts.append(n.name)
                self.writeln("  ".join(parts) if parts else paint("(пусто)", C.DIM))
            else:
                for n in entries:
                    kind = "d" if n.type == "dir" else "-"
                    mode = f"{n.mode:o}".rjust(4, "0")
                    mtime = datetime.fromtimestamp(n.mtime).strftime("%b %d %H:%M")
                    name = paint(n.name, C.BRIGHT_BLUE, C.BOLD) if n.type == "dir" else n.name
                    self.writeln(
                        f"{kind}{mode}  {n.uid:<6} {n.size:>8}  {mtime}  {name}"
                    )
            if i != len(paths) - 1:
                self.writeln()
        return rc

    @cmd("tree", "Дерево каталогов", "tree [путь]")
    def cmd_tree(self, args: list[str]) -> int:
        path = args[0] if args else self.cwd
        try:
            node = self.rt.fs.stat(path, self.cwd)
        except FileNotFoundError:
            self.err(f"нет такого пути: {path}")
            return 1
        shown = self.rt.fs.normalize(path, self.cwd)
        self.writeln(paint(shown, C.BRIGHT_BLUE, C.BOLD))
        for line in self.rt.fs.tree(path, self.cwd):
            self.writeln(line)
        return 0

    @cmd("cat", "Показать файл", "cat <файл...>")
    def cmd_cat(self, args: list[str]) -> int:
        if not args:
            self.err("cat: укажите файл")
            return 1
        rc = 0
        for path in args:
            try:
                text = self.rt.fs.read_text(path, self.cwd)
                self.write(text)
                if text and not text.endswith("\n"):
                    self.writeln()
            except FileNotFoundError:
                self.err(f"cat: {path}: нет такого файла")
                rc = 1
            except FSError as e:
                self.err(f"cat: {e}")
                rc = 1
        return rc

    @cmd("head", "Первые строки файла", "head [-n N] <файл>")
    def cmd_head(self, args: list[str]) -> int:
        n = 10
        paths = []
        i = 0
        while i < len(args):
            if args[i] in ("-n", "--lines") and i + 1 < len(args):
                n = int(args[i + 1])
                i += 2
            else:
                paths.append(args[i])
                i += 1
        if not paths:
            self.err("head: укажите файл")
            return 1
        try:
            lines = self.rt.fs.read_text(paths[0], self.cwd).splitlines()
        except FileNotFoundError:
            self.err("нет такого файла")
            return 1
        for line in lines[:n]:
            self.writeln(line)
        return 0

    @cmd("tail", "Последние строки файла", "tail [-n N] <файл>")
    def cmd_tail(self, args: list[str]) -> int:
        n = 10
        paths = []
        i = 0
        while i < len(args):
            if args[i] in ("-n", "--lines") and i + 1 < len(args):
                n = int(args[i + 1])
                i += 2
            else:
                paths.append(args[i])
                i += 1
        if not paths:
            self.err("tail: укажите файл")
            return 1
        try:
            lines = self.rt.fs.read_text(paths[0], self.cwd).splitlines()
        except FileNotFoundError:
            self.err("нет такого файла")
            return 1
        for line in lines[-n:]:
            self.writeln(line)
        return 0

    @cmd("wc", "Подсчёт строк/слов/байт", "wc <файл>")
    def cmd_wc(self, args: list[str]) -> int:
        if not args:
            self.err("wc: укажите файл")
            return 1
        try:
            data = self.rt.fs.read_bytes(args[0], self.cwd)
        except FileNotFoundError:
            self.err("нет такого файла")
            return 1
        text = data.decode("utf-8", errors="replace")
        lines = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
        words = len(text.split())
        self.writeln(f"{lines:6} {words:6} {len(data):6} {args[0]}")
        return 0

    @cmd("grep", "Поиск строки в файле", "grep <шаблон> <файл>")
    def cmd_grep(self, args: list[str]) -> int:
        if len(args) < 2:
            self.err("использование: grep <шаблон> <файл>")
            return 2
        pat, path = args[0], args[1]
        try:
            lines = self.rt.fs.read_text(path, self.cwd).splitlines()
        except FileNotFoundError:
            self.err("нет такого файла")
            return 1
        found = 0
        for i, line in enumerate(lines, 1):
            if pat in line:
                hi = line.replace(pat, paint(pat, C.BOLD, C.RED))
                self.writeln(f"{paint(str(i), C.GREEN)}:{hi}")
                found += 1
        return 0 if found else 1

    @cmd("touch", "Создать пустой файл", "touch <файл>")
    def cmd_touch(self, args: list[str]) -> int:
        if not args:
            self.err("touch: укажите имя")
            return 1
        try:
            self.rt.fs.touch(args[0], self.cwd, uid=self.user)
        except (FSError, FileNotFoundError) as e:
            self.err(str(e))
            return 1
        return 0

    @cmd("mkdir", "Создать каталог", "mkdir <путь>")
    def cmd_mkdir(self, args: list[str]) -> int:
        if not args:
            self.err("mkdir: укажите имя")
            return 1
        try:
            self.rt.fs.mkdir(args[0], self.cwd, uid=self.user)
        except (FSError, FileNotFoundError) as e:
            self.err(str(e))
            return 1
        return 0

    @cmd("rm", "Удалить файл или каталог", "rm [-r] <путь>")
    def cmd_rm(self, args: list[str]) -> int:
        recursive = False
        paths = []
        for a in args:
            if a in ("-r", "-rf", "-fr", "--recursive"):
                recursive = True
            elif a == "-rf/" or a.startswith("-"):
                if "r" in a:
                    recursive = True
            else:
                paths.append(a)
        if not paths:
            self.err("rm: укажите путь")
            return 1
        for path in paths:
            full = self.rt.fs.normalize(path, self.cwd)
            if full == "/":
                self.err("rm: отказ удалять корень файловой системы")
                return 1
            try:
                self.rt.fs.remove(path, self.cwd, recursive=recursive)
            except FileNotFoundError:
                self.err(f"rm: {path}: нет такого файла")
                return 1
            except FSError as e:
                self.err(str(e))
                return 1
        return 0

    @cmd("rmdir", "Удалить пустой каталог", "rmdir <путь>")
    def cmd_rmdir(self, args: list[str]) -> int:
        if not args:
            self.err("rmdir: укажите путь")
            return 1
        try:
            node = self.rt.fs.stat(args[0], self.cwd)
            if node.type != "dir":
                self.err("не каталог")
                return 1
            self.rt.fs.remove(args[0], self.cwd, recursive=False)
        except (FSError, FileNotFoundError) as e:
            self.err(str(e))
            return 1
        return 0

    @cmd("cp", "Копировать файл", "cp <откуда> <куда>")
    def cmd_cp(self, args: list[str]) -> int:
        if len(args) < 2:
            self.err("использование: cp <откуда> <куда>")
            return 2
        src, dst = args[0], args[1]
        try:
            if self.rt.fs.exists(dst, self.cwd):
                node = self.rt.fs.stat(dst, self.cwd)
                if node.type == "dir":
                    dst = self.rt.fs.normalize(dst, self.cwd).rstrip("/") + "/" + self.rt.fs.basename(
                        self.rt.fs.normalize(src, self.cwd)
                    )
            self.rt.fs.copy_file(src, dst, self.cwd)
        except (FSError, FileNotFoundError) as e:
            self.err(str(e))
            return 1
        return 0

    @cmd("mv", "Переименовать / переместить", "mv <откуда> <куда>")
    def cmd_mv(self, args: list[str]) -> int:
        if len(args) < 2:
            self.err("использование: mv <откуда> <куда>")
            return 2
        try:
            self.rt.fs.rename(args[0], args[1], self.cwd)
        except (FSError, FileNotFoundError) as e:
            self.err(str(e))
            return 1
        return 0

    @cmd("write", "Записать текст в файл (строки до одиночной точки)", "write <файл>")
    def cmd_write(self, args: list[str]) -> int:
        if not args:
            self.err("использование: write <файл>")
            return 2
        self.writeln(paint("Вводите текст. Одиночная точка на строке — конец.", C.DIM))
        lines: list[str] = []
        while True:
            try:
                line = self.read("")
            except EOFError:
                break
            if line == ".":
                break
            lines.append(line)
        data = "\n".join(lines)
        if data:
            data += "\n"
        try:
            self.rt.fs.write(args[0], data, self.cwd, uid=self.user)
        except (FSError, FileNotFoundError) as e:
            self.err(str(e))
            return 1
        self.ok(f"записано {len(data)} байт → {args[0]}")
        return 0

    @cmd("stat", "Метаданные inode", "stat <путь>")
    def cmd_stat(self, args: list[str]) -> int:
        path = args[0] if args else self.cwd
        try:
            n = self.rt.fs.stat(path, self.cwd)
        except FileNotFoundError:
            self.err("нет такого пути")
            return 1
        self.writeln(f"  файл: {self.rt.fs.normalize(path, self.cwd)}")
        self.writeln(f"  inode: {n.ino}   тип: {n.type}   режим: {n.mode:o}")
        self.writeln(f"  владелец: {n.uid}   размер: {n.size} байт")
        self.writeln(f"  блоков: {len(n.blocks)}  LBA: {n.blocks or '—'}")
        self.writeln(f"  создан: {datetime.fromtimestamp(n.ctime)}")
        self.writeln(f"  изменён: {datetime.fromtimestamp(n.mtime)}")
        return 0

    @cmd("df", "Место на виртуальном диске")
    def cmd_df(self, args: list[str]) -> int:
        d = self.rt.fs.df()
        used = d["meta_blocks"] + d["data_blocks_used"]
        total = d["total_blocks"]
        pct = int(used * 100 / total) if total else 0
        self.writeln(
            f"ФС     блоки {d['block_size']}B   "
            f"всего {total}   занято {used}   свободно {d['free_blocks']}   {pct}%"
        )
        self.writeln(f"inode: {d['inodes']}")
        return 0

    @cmd("ps", "Таблица процессов LibOS")
    def cmd_ps(self, args: list[str]) -> int:
        self.writeln(
            f"{'PID':>5} {'PPID':>5} {'STATE':<9} {'PAGES':>5} {'USER':<6} CMD"
        )
        for p in self.rt.proc.all():
            self.writeln(
                f"{p.pid:>5} {p.ppid:>5} {p.state.value:<9} {p.pages:>5} {p.uid:<6} {p.cmd}"
            )
        return 0

    @cmd("kill", "Завершить процесс", "kill <pid>")
    def cmd_kill(self, args: list[str]) -> int:
        if not args:
            self.err("использование: kill <pid>")
            return 2
        try:
            pid = int(args[0])
        except ValueError:
            self.err("pid должен быть числом")
            return 2
        try:
            pcb = self.rt.proc.kill(pid)
        except (ProcessLookupError, PermissionError) as e:
            self.err(str(e))
            return 1
        self.rt.mem.release_pid(pid)
        self.ok(f"процесс {pid} ({pcb.name}) завершён")
        return 0

    @cmd("exec", "Запустить встроенную программу", "exec <hello|waste|worker> [арг]")
    def cmd_exec(self, args: list[str]) -> int:
        if not args:
            self.err("программы: hello, waste, worker")
            return 2
        name = args[0]
        programs = {
            "hello": self._prog_hello,
            "waste": self._prog_waste,
            "worker": self._prog_worker,
        }
        fn = programs.get(name)
        if fn is None:
            self.err(f"нет программы '{name}'. доступны: {', '.join(programs)}")
            return 127
        pages = 2
        pcb = self.rt.proc.spawn(
            name=name,
            cmd="exec " + " ".join(args),
            ppid=self.rt.shell_pid,
            uid=self.user,
            cwd=self.cwd,
            pages=pages,
        )
        try:
            self.rt.mem.alloc(pcb.pid, pages)
        except MemoryError as e:
            self.err(str(e))
            pcb.state = ProcState.EXITED
            return 1
        try:
            code = fn(args[1:])
        finally:
            pcb.state = ProcState.EXITED
            pcb.exit_code = 0
            pcb.exited = time.time()
            self.rt.mem.release_pid(pcb.pid)
            self.rt.proc.reap(pcb.pid)
        return code

    def _prog_hello(self, args: list[str]) -> int:
        who = args[0] if args else self.user
        self.writeln(paint(f"hello, {who}! это userspace над экзоядром.", C.GREEN))
        return 0

    def _prog_waste(self, args: list[str]) -> int:
        n = int(args[0]) if args else 4
        try:
            dummy = self.rt.proc.spawn("waste-child", "waste", ppid=self.rt.shell_pid, pages=n)
            self.rt.mem.alloc(dummy.pid, n)
            st = self.rt.mem.stats()
            self.writeln(f"выделено {n} стр.  занято теперь {st['used']}/{st['total']}")
            self.rt.mem.release_pid(dummy.pid)
            self.rt.proc.reap(dummy.pid)
        except MemoryError as e:
            self.err(str(e))
            return 1
        return 0

    def _prog_worker(self, args: list[str]) -> int:
        ticks = int(args[0]) if args else 8
        for i in range(ticks):
            t = self.rt.cpu_yield()
            self.writeln(f"  worker tick {i + 1}/{ticks}  cpu={t}")
        return 0

    @cmd("mem", "Память LibOS (страницы от экзоядра)", aliases=("free",))
    def cmd_mem(self, args: list[str]) -> int:
        st = self.rt.mem.stats()
        rm = self.rt.exo.resource_map()
        self.writeln(paint("LibOS allocator", C.BOLD, C.CYAN))
        self.writeln(
            f"  страницы: {st['used']}/{st['total']} занято  "
            f"({st['bytes_used'] // 1024} / {st['bytes_total'] // 1024} KiB)  "
            f"page={st['page_size']}"
        )
        self.writeln(paint("Экзоядро / физика", C.BOLD, C.CYAN))
        used_phys = rm["ram_pages_total"] - rm["ram_pages_free"]
        self.writeln(
            f"  RAM: {used_phys}/{rm['ram_pages_total']} стр.  "
            f"свободно {rm['ram_pages_free']} × {rm['ram_page_size']} B"
        )
        return 0

    @cmd("caps", "Capability текущего LibOS", aliases=("cap", "capabilities"))
    def cmd_caps(self, args: list[str]) -> int:
        caps = self.rt.exo.cap_list(self.rt.principal)
        self.writeln(paint(f"capability principal {self.rt.principal} ({len(caps)} шт.)", C.BOLD, C.CYAN))
        by: dict[str, int] = {}
        for c in caps:
            by[c.type.value] = by.get(c.type.value, 0) + 1
        self.writeln("  " + ", ".join(f"{k}: {v}" for k, v in sorted(by.items())))
        show = caps if "--all" in args else caps[:24]
        for c in show:
            self.writeln("  " + c.summary())
        if len(caps) > len(show):
            self.writeln(paint(f"  … ещё {len(caps) - len(show)} (caps --all)", C.DIM))
        return 0

    @cmd("resources", "Карта ресурсов экзоядра", aliases=("res",))
    def cmd_resources(self, args: list[str]) -> int:
        rm = self.rt.exo.resource_map()
        self.writeln(paint("exokernel resource map", C.BOLD, C.CYAN))
        for k, v in rm.items():
            if k == "uptime":
                self.writeln(f"  {k:22} {v:.3f} s")
            else:
                self.writeln(f"  {k:22} {v}")
        return 0

    @cmd("dmesg", "Журнал экзоядра")
    def cmd_dmesg(self, args: list[str]) -> int:
        for ts, msg in self.rt.exo.dmesg():
            stamp = paint(f"[{ts:10.6f}]", C.GRAY)
            self.writeln(f"{stamp} {msg}")
        return 0

    @cmd("uname", "Имя системы")
    def cmd_uname(self, args: list[str]) -> int:
        if args and args[0] in ("-a", "--all"):
            self.writeln(
                f"PythonOS {self.rt.hostname} {__version__} exokernel PyEMU ExoCore-1 python"
            )
        else:
            self.writeln("PythonOS")
        return 0

    @cmd("whoami", "Текущий пользователь")
    def cmd_whoami(self, args: list[str]) -> int:
        self.writeln(self.user)
        return 0

    @cmd("hostname", "Имя машины")
    def cmd_hostname(self, args: list[str]) -> int:
        self.writeln(self.rt.hostname)
        return 0

    @cmd("date", "Дата и время")
    def cmd_date(self, args: list[str]) -> int:
        self.writeln(datetime.now().strftime("%a %b %d %H:%M:%S %Y"))
        return 0

    @cmd("cal", "Календарь")
    def cmd_cal(self, args: list[str]) -> int:
        now = datetime.now()
        self.write(calendar.month(now.year, now.month))
        return 0

    @cmd("uptime", "Время с загрузки")
    def cmd_uptime(self, args: list[str]) -> int:
        u = self.rt.uptime()
        mins, sec = divmod(int(u), 60)
        hrs, mins = divmod(mins, 60)
        nproc = len(self.rt.proc.running())
        self.writeln(
            f"up {hrs}h {mins}m {sec}s,  {nproc} process running,  "
            f"ticks={self.rt.exo.machine.cpu.ticks}"
        )
        return 0

    @cmd("history", "История команд")
    def cmd_history(self, args: list[str]) -> int:
        for i, line in enumerate(self.history, 1):
            self.writeln(f"{i:4}  {line}")
        return 0

    @cmd("sync", "Сбросить ФС на виртуальный диск")
    def cmd_sync(self, args: list[str]) -> int:
        self.rt.sync()
        self.ok("filesystem synced")
        return 0

    @cmd("calc", "Калькулятор", "calc <выражение>")
    def cmd_calc(self, args: list[str]) -> int:
        if not args:
            self.err("пример: calc 2 + 2 * 8")
            return 2
        expr = " ".join(args)
        allowed = set("0123456789+-*/().% eE ")
        if any(ch not in allowed for ch in expr):
            self.err("только числа и + - * / % ( )")
            return 1
        try:
            val = eval(expr, {"__builtins__": {}}, {})  # noqa: S307  educational calculator
        except Exception as e:
            self.err(f"не могу посчитать: {e}")
            return 1
        self.writeln(str(val))
        return 0

    @cmd("koch", "Писать «koch golda» бесконечно (Ctrl+C — стоп)")
    def cmd_koch(self, args: list[str]) -> int:
        while True:
            self.writeln("koch golda")
            self.rt.cpu_yield()

    @cmd("fortune", "Случайная цитата")
    def cmd_fortune(self, args: list[str]) -> int:
        try:
            blob = self.rt.fs.read_text("/usr/share/fortune.txt")
            parts = [p.strip() for p in blob.split("%") if p.strip()]
        except Exception:
            parts = ["Экзоядро смотрит на файл и видит только блоки."]
        self.writeln(paint(random.choice(parts), C.YELLOW))
        return 0

    @cmd("neofetch", "Картинка системы", aliases=("about", "fetch"))
    def cmd_neofetch(self, args: list[str]) -> int:
        rm = self.rt.exo.resource_map()
        st = self.rt.mem.stats()
        logo = [
            r"  ____        _   _                 ___  ____  ",
            r" |  _ \ _   _| |_| |__   ___  _ __ / _ \/ ___| ",
            r" | |_) | | | | __| '_ \ / _ \| '_ \| | | \___ \ ",
            r" |  __/| |_| | |_| | | | (_) | | | | |_| |___) |",
            r" |_|    \__, |\__|_| |_|\___/|_| |_|\___/|____/ ",
            r"        |___/      exokernel edition            ",
            r"                                                ",
            r"                                                ",
        ]
        info = [
            f"{paint(self.user, C.BOLD)}@{paint(self.rt.hostname, C.BOLD)}",
            paint("-----------", C.DIM),
            f"{paint('OS', C.CYAN)}: PythonOS {__version__}",
            f"{paint('Kernel', C.CYAN)}: exokernel (capability)",
            f"{paint('LibOS', C.CYAN)}: ExoLib / vfs+proc+mem",
            f"{paint('Host', C.CYAN)}: {self.rt.hostname}",
            f"{paint('CPU', C.CYAN)}: PyEMU ExoCore-1",
            f"{paint('Memory', C.CYAN)}: {st['bytes_used'] // 1024}KiB / {st['bytes_total'] // 1024}KiB",
            f"{paint('Disk', C.CYAN)}: {rm['disk_blocks_total'] - rm['disk_blocks_free']}/{rm['disk_blocks_total']} blk",
            f"{paint('Caps', C.CYAN)}: {rm['capabilities']}",
            f"{paint('Uptime', C.CYAN)}: {int(rm['uptime'])}s",
            f"{paint('Shell', C.CYAN)}: pysh",
        ]
        while len(logo) < len(info):
            logo.append(" " * 48)
        for left, right in zip(logo, info):
            self.writeln(paint(left, C.BRIGHT_CYAN) + "  " + right)
        return 0

    @cmd("man", "Коротко об архитектуре", "man [kernel|libos|cap|fs]")
    def cmd_man(self, args: list[str]) -> int:
        topic = (args[0] if args else "kernel").lower()
        pages = {
            "kernel": (
                "EXOKERNEL\n"
                "  Экзоядро не даёт файлов и процессов. Оно мультиплексирует\n"
                "  страницы RAM, блоки диска, консоль и CPU и выдаёт на них\n"
                "  неподделываемые capability. Идея — MIT Exokernel (1995).\n"
                "  Смотрите: dmesg, resources, caps."
            ),
            "libos": (
                "LIBOS\n"
                "  Библиотечная ОС поверх экзоядра. Здесь живут VFS, таблица\n"
                "  процессов и аллокатор страниц. Другая LibOS могла бы\n"
                "  реализовать совсем другие абстракции на том же ядре."
            ),
            "cap": (
                "CAPABILITY\n"
                "  Случайный 128-битный токен + тип ресурса + права rwxg.\n"
                "  Без токена ядро не отдаст ни байта. GRANT позволяет\n"
                "  передать ключ другому principal."
            ),
            "fs": (
                "FILESYSTEM\n"
                "  Inode-ФС в LibOS. Блок 0 — суперблок PYEXO1, блоки 1–63\n"
                "  метаданные JSON, остальные — данные файлов. Ядро об этом\n"
                "  не знает: для него это просто write(cap, bytes)."
            ),
        }
        text = pages.get(topic)
        if text is None:
            self.err("темы: kernel, libos, cap, fs")
            return 1
        self.writeln(text)
        return 0

    @cmd("sudo", "Стать root... или нет")
    def cmd_sudo(self, args: list[str]) -> int:
        self.writeln(paint("user is not in the sudoers file. this incident will be reported.", C.RED))
        self.rt.fs.append("/var/log/boot.log", f"sudo attempt by {self.user}\n")
        return 1

    @cmd("reboot", "Перезагрузить (выйти с кодом 75)")
    def cmd_reboot(self, args: list[str]) -> int:
        self.writeln("Rebooting...")
        self.rt.sync()
        self.running = False
        self.exit_code = 75
        return 75

    @cmd("shutdown", "Выключить систему", aliases=("exit", "logout", "poweroff", "quit"))
    def cmd_shutdown(self, args: list[str]) -> int:
        self.writeln("PythonOS halt.")
        self.rt.sync()
        self.running = False
        return 0

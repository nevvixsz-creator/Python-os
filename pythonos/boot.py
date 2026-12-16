"""Загрузчик: POST → экзоядро → LibOS → шелл."""

from __future__ import annotations

import argparse
import sys
import time

from pythonos import __version__
from pythonos.libos.ansi import C, paint
from pythonos.libos.runtime import boot_machine
from pythonos.libos.shell import Shell


BANNER = r"""
 ____        _   _                 ___  ____
|  _ \ _   _| |_| |__   ___  _ __ / _ \/ ___|
| |_) | | | | __| '_ \ / _ \| '_ \| | | \___ \
|  __/| |_| | |_| | | | (_) | | | | |_| |___) |
|_|    \__, |\__|_| |_|\___/|_| |_|\___/|____/
       |___/     Exokernel Edition
"""


def _dmesg_line(ts: float, msg: str) -> str:
    stamp = paint(f"[{ts:10.6f}]", C.GRAY)
    return f"{stamp} {msg}"


def boot(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PythonOS — учебная ОС с экзоядром")
    parser.add_argument("--fast", action="store_true", help="без пауз при загрузке")
    parser.add_argument("--no-login", action="store_true", help="пропустить login")
    parser.add_argument("--pages", type=int, default=128, help="число страниц RAM")
    parser.add_argument("--blocks", type=int, default=2048, help="число блоков диска")
    parser.add_argument(
        "-c",
        "--command",
        action="append",
        default=[],
        help="выполнить команду (можно несколько раз) и выйти",
    )
    args = parser.parse_args(argv)

    delay = 0.0 if args.fast else 0.04
    out = sys.stdout.write
    flush = sys.stdout.flush

    out(paint(BANNER, C.BRIGHT_CYAN, C.BOLD) + "\n")
    out(paint(f"  PythonOS {__version__}   capability exokernel   libOS ExoLib\n\n", C.DIM))
    flush()

    steps = [
        "firmware: POST ok",
        "firmware: detecting ram / disk / uart",
        "loader: jumping to exo_start()",
    ]
    t0 = time.monotonic()
    for msg in steps:
        ts = time.monotonic() - t0
        out(_dmesg_line(ts, msg) + "\n")
        flush()
        if delay:
            time.sleep(delay)

    machine, exo, rt = boot_machine(n_pages=args.pages, n_blocks=args.blocks)
    how = rt.mount()
    exo.klog(f"libos: mount result = {how}")
    exo.klog("libos: init spawned, pysh ready")

    for ts, msg in exo.dmesg():
        out(_dmesg_line(ts, msg) + "\n")
        flush()
        if delay:
            time.sleep(delay * 0.6)

    out("\n")
    out(paint(f"  {machine.ram.n_pages} pages RAM, ", C.GREEN))
    out(paint(f"{machine.disk.n_blocks} disk blocks, ", C.GREEN))
    out(paint(f"fs {how}\n\n", C.GREEN))
    flush()

    user = "user"
    if not args.command and not args.no_login:
        user = _login(rt)

    shell = Shell(rt)
    shell.user = user
    pcb = rt.proc.get(rt.shell_pid)
    if pcb:
        pcb.uid = user

    if args.command:
        code = 0
        try:
            for line in args.command:
                code = shell.dispatch(line)
        finally:
            try:
                rt.sync()
            except Exception:
                pass
        return code

    try:
        code = shell.repl()
    except KeyboardInterrupt:
        rt.con_write("\n")
        code = 130
    finally:
        try:
            rt.sync()
        except Exception:
            pass
    return code


def _login(rt) -> str:
    """Простой login. Пароль по умолчанию: user (или пустой)."""
    try:
        import getpass
    except ImportError:
        getpass = None  # type: ignore[assignment]

    try:
        name = rt.con_read(paint("pythonos login: ", C.BOLD)).strip() or "user"
    except (EOFError, KeyboardInterrupt):
        name = "user"
        rt.con_write("\n")
    try:
        if getpass and sys.stdin.isatty():
            pw = getpass.getpass("password: ")
        else:
            pw = rt.con_read("password: ")
    except (EOFError, KeyboardInterrupt):
        pw = ""
        rt.con_write("\n")
    if name not in ("user", "root") or pw not in ("", "user", "python", "os"):
        rt.con_write(paint("подсказка: user / user  (пустой пароль тоже сойдёт)\n", C.DIM))
    rt.con_write("\n")
    return name


def main() -> None:
    raise SystemExit(boot())

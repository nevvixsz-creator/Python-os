# PythonOS

Учебная операционная система на чистом Python с **экзоядром**.

Ядро не знает, что такое файл или процесс. Оно только безопасно
мультиплексирует железо и выдаёт на него неподделываемые **capability**.
Файлы, каталоги, процессы и шелл живут в **LibOS** — библиотечной ОС
поверх ядра.

```
железо (RAM / диск / консоль / CPU)
        ▲
        │ только ядро
        │
   экзоядро  ─── capability (rwxg)
        ▲
        │ syscalls: page_*, block_*, console_*, cpu_*
        │
      LibOS  ─── VFS · процессы · память · pysh
        ▲
        │
     команды  ls, cat, ps, caps, dmesg, …
```

Идея экзоядра — MIT, Dawson Engler и Frans Kaashoek, середина 1990-х:
*exterminate all operating system abstractions*.

## Запуск

Нужен Python 3.10+. Зависимостей нет.

```bash
python3 main.py
```

или

```bash
python3 -m pythonos
```

Полезные флаги:

| флаг | смысл |
|------|--------|
| `--fast` | без пауз при загрузке |
| `--no-login` | сразу в шелл |
| `-c 'ls /'` | одна команда и выход (можно несколько `-c`) |
| `--pages 256` | размер RAM в страницах (по 4 KiB) |
| `--blocks 4096` | размер диска в блоках (по 512 B) |

Логин: `user` / `user` (пустой пароль тоже принимается).

Виртуальный диск сохраняется в `disk.img` в текущей папке.

## Команды шелла

**Файлы:** `ls`, `cd`, `pwd`, `cat`, `tree`, `mkdir`, `touch`, `rm`, `cp`, `mv`, `write`, `stat`, `df`, `head`, `tail`, `wc`, `grep`

**Система:** `ps`, `kill`, `exec`, `mem`, `caps`, `resources`, `dmesg`, `uname`, `uptime`, `sync`, `neofetch`

**Прочее:** `help`, `man kernel`, `calc`, `fortune`, `clear`, `history`, `shutdown`

Встроенные программы: `exec hello`, `exec worker 5`, `exec waste 4`.

## Архитектура

| слой | где | что делает |
|------|-----|------------|
| Hardware | `pythonos/kernel/hardware.py` | страницы RAM, блоки диска, UART-консоль, таймер |
| Capability | `pythonos/kernel/capability.py` | токен + тип ресурса + права `rwxg` |
| Exokernel | `pythonos/kernel/exo.py` | единственная точка доступа к железу |
| LibOS FS | `pythonos/libos/fs.py` | inode-ФС поверх блочных capability |
| LibOS proc/mem | `pythonos/libos/process.py`, `memory.py` | PCB и аллокатор страниц |
| Shell | `pythonos/libos/shell.py` | `pysh` |
| Boot | `pythonos/boot.py` | POST → ядро → mount → login → REPL |

### Как устроены capability

Любое чтение страницы выглядит так:

```python
data = exo.page_read(token, offset, length)
```

Ядро проверяет: токен существует, это PAGE, есть право READ —
и только тогда копирует байты из физической страницы. Подделать
токен нельзя: это 128 случайных бит, таблица живёт только в ядре.

### Как устроена ФС

- блок 0 — суперблок `PYEXO1`
- блоки 1–63 — JSON с inode-таблицей
- остальные — данные файлов, выделенные через `exo.block_alloc`

Экзоядро об inode не знает. Для него это просто `block_write(cap, bytes)`.

## Пример сессии

```
user@pythonos:~ $ ls /
README.txt  bin/  etc/  home/  tmp/  usr/  var/
user@pythonos:~ $ cat welcome.txt
Привет!
user@pythonos:~ $ echo hello > notes.txt
user@pythonos:~ $ neofetch
user@pythonos:~ $ dmesg
user@pythonos:~ $ caps
user@pythonos:~ $ man kernel
user@pythonos:~ $ shutdown
```

## Лицензия

MIT. См. [LICENSE](LICENSE).

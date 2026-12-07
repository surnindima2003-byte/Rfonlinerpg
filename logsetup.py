"""Логи сервера: обычные сообщения — в stdout, предупреждения и ошибки — в stderr.

Раньше logging.basicConfig писал всё в stderr, а Railway помечает каждую строку из stderr как error:
«Игра доступна на порту 8080» выглядела ошибкой, и настоящие ошибки терялись среди обычных сообщений.
Формат строк прежний (УРОВЕНЬ:модуль:текст).
"""
import logging
import sys

FORMAT = "%(levelname)s:%(name)s:%(message)s"


class _Below(logging.Filter):
    def __init__(self, level):
        super().__init__()
        self.level = level

    def filter(self, record):
        return record.levelno < self.level


def setup(level=logging.INFO, out=None, err=None):
    """Настроить корневой логгер. out/err — потоки (по умолчанию sys.stdout / sys.stderr)."""
    fmt = logging.Formatter(FORMAT)
    info = logging.StreamHandler(out or sys.stdout)
    info.setLevel(logging.DEBUG)
    info.addFilter(_Below(logging.WARNING))
    info.setFormatter(fmt)
    warn = logging.StreamHandler(err or sys.stderr)
    warn.setLevel(logging.WARNING)
    warn.setFormatter(fmt)
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    root.addHandler(info)
    root.addHandler(warn)
    root.setLevel(level)

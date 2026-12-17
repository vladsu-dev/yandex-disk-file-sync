"""Чтение и проверка настроек из config.ini"""

import configparser
import os
import stat
from dataclasses import dataclass, field
from io import TextIOWrapper
from math import isfinite
from pathlib import Path
from threading import TIMEOUT_MAX

from .local_files import open_regular_file


class ConfigError(Exception):
    """Ошибка настроек, которую можно исправить перед запуском"""


@dataclass(frozen=True)
class Settings:
    """Пять параметров из файла config.ini"""

    local_dir: str
    remote_dir: str
    token: str = field(repr=False)
    interval: float
    log_file: str
    config_status: os.stat_result = field(repr=False)


def required(values, name):
    """Возвращает непустой параметр из config.ini или сообщает, что заполнить"""
    value = (values.get(name) or "").strip()
    if not value:
        raise ConfigError(f"Укажите {name} в файле config.ini")
    if "\0" in value:
        raise ConfigError(f"Удалите нулевой символ из {name} в config.ini")
    return value


def absolute_path(value, base):
    """Разрешает относительный путь от каталога с config.ini"""
    return os.path.realpath(os.path.join(base, os.path.expanduser(value)))


def parse_interval(value):
    """Проверяет, что пауза задана положительным числом секунд"""
    try:
        interval = float(value)
    except ValueError:
        raise ConfigError(
            "Параметр interval должен быть положительным числом секунд"
        ) from None
    if not isfinite(interval) or interval <= 0:
        raise ConfigError(
            "Параметр interval должен быть конечным положительным числом"
        )
    if interval >= TIMEOUT_MAX:
        raise ConfigError("Уменьшите значение interval")
    return interval


def normalize_remote_dir(value):
    """Приводит путь к виду disk:/папка и исключает корень Диска"""
    path = value.removeprefix("disk:").strip("/")
    if (
        ":" in path
        or "\\" in path
        or any(part in ("", ".", "..") for part in path.split("/"))
    ):
        raise ConfigError(
            "Параметр remote_dir должен указывать на папку, "
            "например disk:/Backup"
        )
    return f"disk:/{path}"


def file_status(path):
    """Возвращает сведения о файле, если путь существует"""
    try:
        return os.stat(path)
    except FileNotFoundError:
        return None


def is_inside(path, directory, directory_status):
    """Проверяет принадлежность к папке по пути и по файловой системе"""
    ancestors = Path(path).parents
    if directory in ancestors:
        return True
    return any(
        status is not None and os.path.samestat(status, directory_status)
        for status in map(file_status, ancestors)
    )


def aliases_source_file(directory, status):
    """Ищет жёсткую ссылку на конфиг или журнал в локальной папке"""
    if status is None or status.st_nlink < 2:
        return False
    with os.scandir(directory) as entries:
        return any(
            os.path.samestat(entry.stat(follow_symlinks=False), status)
            for entry in entries
        )


def validate_paths(local_dir, log_file, config_path):
    """Не допускает попадания настроек и собственного журнала в зеркало"""
    try:
        directory = os.stat(local_dir)
        config = os.stat(config_path)
        log = file_status(log_file)
        if log is not None and not stat.S_ISREG(log.st_mode):
            raise ConfigError(
                "Параметр log_file должен указывать на обычный файл"
            )
        if (
            is_inside(log_file, Path(local_dir), directory)
            or (log is not None and os.path.samestat(log, config))
            or aliases_source_file(local_dir, log)
        ):
            raise ConfigError(
                "Укажите log_file вне local_dir и отдельно от config.ini"
            )
        if is_inside(
            config_path, Path(local_dir), directory
        ) or aliases_source_file(local_dir, config):
            raise ConfigError(
                "local_dir должна находиться отдельно от файла config.ini"
            )
    except OSError:
        raise ConfigError(
            "Не удалось проверить local_dir, log_file и config.ini"
        ) from None


def read_config(config_path):
    """Читает раздел settings из config.ini через configparser"""
    parser = configparser.ConfigParser(interpolation=None)
    try:
        with (
            open_regular_file(config_path) as binary,
            TextIOWrapper(binary, encoding="utf-8-sig") as stream,
        ):
            config_status = os.fstat(binary.fileno())
            parser.read_file(stream)
    except (OSError, UnicodeError):
        raise ConfigError(
            "Не удалось прочитать config.ini. "
            "Создайте его из config.example.ini"
        ) from None
    except configparser.Error:
        raise ConfigError(
            "Проверьте синтаксис config.ini. "
            "Пример находится в config.example.ini"
        ) from None
    if not parser.has_section("settings"):
        raise ConfigError("Добавьте раздел [settings] в файл config.ini")
    return parser["settings"], config_status


def read_settings(config_file="config.ini"):
    """Читает и проверяет настройки из config.ini"""
    config_path = os.path.realpath(config_file)
    base = os.path.dirname(config_path)
    values, config_status = read_config(config_path)

    local_dir = absolute_path(required(values, "local_dir"), base)
    if not os.path.isdir(local_dir):
        raise ConfigError(
            f"Папка local_dir не существует или недоступна: {local_dir}"
        )

    log_file = absolute_path(required(values, "log_file"), base)
    validate_paths(local_dir, log_file, config_path)

    token = required(values, "token")
    if (
        not token.isascii()
        or not token.isprintable()
        or any(char.isspace() for char in token)
    ):
        raise ConfigError(
            "Укажите token без пробелов и префикса OAuth"
        )
    return Settings(
        local_dir=local_dir,
        remote_dir=normalize_remote_dir(required(values, "remote_dir")),
        token=token,
        interval=parse_interval(required(values, "interval")),
        log_file=log_file,
        config_status=config_status,
    )

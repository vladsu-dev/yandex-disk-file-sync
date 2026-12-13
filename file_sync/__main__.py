"""Точка запуска python -m file_sync"""

import argparse
import os
import sys
import time
from contextlib import contextmanager

from .config import ConfigError, file_status, read_settings
from .storage import CloudConfigError
from .sync import synchronize
from .yandex_disk import YandexDisk


@contextmanager
def file_logger(path):
    """Настраивает лог для CLI и закрывает его при выходе"""
    from loguru import logger

    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        sink = logger.add(
            path.replace("{", "{{").replace("}", "}}"),
            level="INFO",
            encoding="utf-8",
            format="{time:YYYY-MM-DD HH:mm:ss ZZ} | {level:<5} | {message}",
        )
    except OSError:
        raise ConfigError(f"Не удалось открыть LOG_FILE: {path}") from None
    try:
        yield logger
    finally:
        logger.remove(sink)


def protected_files(settings):
    """Запоминает служебные файлы до первой сверки"""
    try:
        log = file_status(settings.log_file)
    except OSError:
        raise ConfigError("Проверьте доступность LOG_FILE") from None
    if log is None:
        return (settings.config_status,)
    return settings.config_status, log


def run(settings, storage, log, once, *, protected=None):
    """Запускает первый цикл сразу, затем выдерживает паузу между циклами"""
    try:
        source = os.stat(settings.local_dir)
    except OSError:
        raise ConfigError("Проверьте доступность LOCAL_DIR") from None
    if protected is None:
        protected = protected_files(settings)
    while True:
        success = synchronize(
            settings.local_dir,
            storage,
            log,
            expected_directory=source,
            protected=protected,
        )
        if once:
            return 0 if success else 1
        try:
            time.sleep(settings.interval)
        except OverflowError:
            raise ConfigError("Уменьшите значение SYNC_INTERVAL") from None


def start(settings, once):
    """Открывает ресурсы и передаёт управление циклу синхронизации"""
    with file_logger(settings.log_file) as log:
        log.info("Сервис запущен. Локальная папка: {}", settings.local_dir)
        protected = protected_files(settings)
        storage = YandexDisk(
            settings.token, settings.remote_dir, protected=protected
        )
        try:
            return run(settings, storage, log, once, protected=protected)
        except CloudConfigError as error:
            log.error("{}", error)
            return 2
        except KeyboardInterrupt:
            log.info("Сервис остановлен пользователем")
            return 0
        finally:
            storage.close()


def main(argv=None):
    """Разбирает параметры запуска и возвращает код выхода"""
    parser = argparse.ArgumentParser(
        description="Синхронизация локальной папки с Яндекс Диском"
    )
    parser.add_argument(
        "--once", action="store_true", help="Выполнить один цикл и выйти"
    )
    args = parser.parse_args(argv)
    try:
        return start(read_settings(), args.once)
    except ConfigError as error:
        print(f"Ошибка настроек: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())

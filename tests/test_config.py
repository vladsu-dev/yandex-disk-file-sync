"""Проверки аргументов запуска и цикла ожидания"""

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

from file_sync.__main__ import run
from file_sync.config import ConfigError, read_settings


class SettingsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = folder.name
        os.mkdir(os.path.join(self.base, "files"))
        self.config = os.path.join(self.base, "config.ini")

    def settings(self, **overrides):
        values = {
            "local_dir": "files",
            "remote_dir": "Документы",
            "token": "test-secret",
            "interval": "0.5",
            "log_file": "logs/sync.log",
        }
        values.update(overrides)
        with open(self.config, "w", encoding="utf-8") as stream:
            stream.write("[settings]\n")
            stream.writelines(
                f"{key} = {value}\n" for key, value in values.items()
            )
        return read_settings(self.config)

    def test_reads_relative_paths_and_hides_token(self):
        settings = self.settings()
        self.assertEqual(
            settings.local_dir, os.path.realpath(f"{self.base}/files")
        )
        self.assertEqual(settings.remote_dir, "disk:/Документы")
        self.assertEqual(settings.interval, 0.5)
        self.assertNotIn("test-secret", repr(settings))

    def test_rejects_missing_directory(self):
        with self.assertRaisesRegex(ConfigError, "local_dir"):
            self.settings(local_dir="missing")

    def test_rejects_cloud_root(self):
        with self.assertRaisesRegex(ConfigError, "remote_dir"):
            self.settings(remote_dir="disk:/")

    def test_rejects_log_inside_synced_directory(self):
        with self.assertRaisesRegex(ConfigError, "log_file"):
            self.settings(log_file="files/sync.log")

    def test_rejects_invalid_period(self):
        for value in ("inf", "nan", "-1", "0", "later"):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(ConfigError, "interval"),
            ):
                self.settings(interval=value)

    def test_next_iteration_runs_after_unsuccessful_cycle(self):
        settings = self.settings()
        with (
            patch(
                "file_sync.__main__.synchronize",
                side_effect=[False, KeyboardInterrupt],
            ) as sync,
            patch("file_sync.__main__.time.sleep") as sleep,
            self.assertRaises(KeyboardInterrupt),
        ):
            run(settings, Mock(), Mock(), once=False)
        self.assertEqual(sync.call_count, 2)
        sleep.assert_called_once_with(settings.interval)

    def test_start_writes_startup_and_token_error_to_file(self):
        from pathlib import Path

        from file_sync.__main__ import start
        from file_sync.storage import CloudConfigError

        settings = self.settings()
        stderr = io.StringIO()
        with patch("file_sync.__main__.YandexDisk") as cloud, redirect_stderr(
            stderr
        ):
            cloud.return_value.get_info.side_effect = CloudConfigError(
                "Проверьте token",
            )
            self.assertEqual(start(settings, once=True), 2)
            cloud.return_value.close.assert_called_once()

        log = Path(settings.log_file).read_text(encoding="utf-8")
        self.assertIn("INFO", log)
        self.assertIn("ERROR", log)
        self.assertIn(settings.local_dir, log)
        self.assertIn("token", log)
        self.assertNotIn(settings.token, log)
        console = stderr.getvalue()
        self.assertIn("Сервис запущен", console)
        self.assertIn(settings.local_dir, console)
        self.assertIn("Проверьте token", console)
        self.assertNotIn(settings.token, console)

    def test_rejects_interval_that_cannot_be_used_by_sleep(self):
        with self.assertRaisesRegex(ConfigError, "interval"):
            self.settings(interval="1e30")

    def test_rejects_config_hard_link_in_source(self):
        self.settings()
        os.link(self.config, os.path.join(self.base, "files", "settings-copy"))
        with self.assertRaisesRegex(ConfigError, "local_dir"):
            self.settings()

    def test_rejects_log_hard_link_to_config(self):
        self.settings()
        os.link(self.config, os.path.join(self.base, "sync.log"))
        with self.assertRaisesRegex(ConfigError, "log_file"):
            self.settings(log_file="sync.log")

    def test_rejects_directory_as_log_file_before_start(self):
        os.mkdir(os.path.join(self.base, "existing"))
        with self.assertRaisesRegex(ConfigError, "log_file"):
            self.settings(log_file="existing")

    def test_rejects_nul_in_cloud_path(self):
        with self.assertRaisesRegex(ConfigError, "remote_dir"):
            self.settings(remote_dir="invalid\0path")

    def test_run_does_not_accept_replacement_folder_between_cycles(self):
        settings = self.settings()
        storage = Mock()
        storage.get_info.side_effect = [{}, {"remote.txt": object()}]

        def replace_source(seconds):
            self.assertEqual(seconds, settings.interval)
            os.rename(settings.local_dir, os.path.join(self.base, "old"))
            os.mkdir(settings.local_dir)
            sleep.side_effect = KeyboardInterrupt

        with (
            patch(
                "file_sync.__main__.time.sleep", side_effect=replace_source
            ) as sleep,
            self.assertRaises(KeyboardInterrupt),
        ):
            run(settings, storage, Mock(), once=False)
        storage.get_info.assert_called_once()
        storage.delete.assert_not_called()

    def test_log_filename_is_literal(self):
        from file_sync.__main__ import file_logger

        settings = self.settings(log_file="logs/{name}.log")
        with file_logger(settings.log_file) as log:
            log.info("Проверка")
        self.assertTrue(os.path.isfile(settings.log_file))

    def test_links_created_between_cycles_are_not_uploaded(self):
        settings = self.settings(log_file="sync.log")
        with open(settings.log_file, "w", encoding="utf-8") as stream:
            stream.write("private")
        storage = Mock()
        storage.get_info.side_effect = [{}, {"old": object()}]

        def link_files(seconds):
            os.link(self.config, os.path.join(settings.local_dir, "a"))
            os.link(settings.log_file, os.path.join(settings.local_dir, "b"))
            sleep.side_effect = KeyboardInterrupt

        with (
            patch(
                "file_sync.__main__.time.sleep", side_effect=link_files
            ) as sleep,
            self.assertRaises(KeyboardInterrupt),
        ):
            run(settings, storage, Mock(), once=False)
        storage.load.assert_not_called()
        storage.delete.assert_not_called()

    def test_rejects_missing_config_file(self):
        missing = os.path.join(self.base, "missing.ini")
        with self.assertRaisesRegex(ConfigError, "config.ini"):
            read_settings(missing)

    def test_rejects_missing_settings_section(self):
        with open(self.config, "w", encoding="utf-8") as stream:
            stream.write("[other]\nlocal_dir = files\n")
        with self.assertRaisesRegex(ConfigError, "settings"):
            read_settings(self.config)

    def test_rejects_malformed_config(self):
        with open(self.config, "w", encoding="utf-8") as stream:
            stream.write("not an ini file\n")
        with self.assertRaisesRegex(ConfigError, "синтаксис"):
            read_settings(self.config)

    def test_rejects_missing_parameter(self):
        with open(self.config, "w", encoding="utf-8") as stream:
            stream.write(
                "[settings]\n"
                "local_dir = files\n"
                "remote_dir = folder\n"
                "interval = 1\n"
                "log_file = logs/sync.log\n"
            )
        with self.assertRaisesRegex(ConfigError, "token"):
            read_settings(self.config)

    def test_reads_percent_in_token_without_interpolation(self):
        settings = self.settings(token="abc%20def")
        self.assertEqual(settings.token, "abc%20def")

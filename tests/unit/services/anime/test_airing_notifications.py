"""Tests for desktop notifications emitted by the airing monitor."""

from __future__ import annotations

import subprocess

from services.anime.airing_notifications import AiringDownloadNotifier, DownloadNotice


class RecordingRunner:
    def __init__(self, returncode: int = 0, stderr: str = "") -> None:
        self.returncode = returncode
        self.stderr = stderr
        self.commands: list[list[str]] = []

    def __call__(self, command, **_kwargs) -> subprocess.CompletedProcess:
        self.commands.append(command)
        return subprocess.CompletedProcess(command, self.returncode, "", self.stderr)


def test_notification_summarizes_episodes_in_one_call():
    runner = RecordingRunner()
    notifier = AiringDownloadNotifier(
        runner=runner, which=lambda name: "/usr/bin/notify-send" if name == "notify-send" else None
    )

    sent = notifier.notify(
        [
            DownloadNotice("Anime A", (2, 3), 2),
            DownloadNotice("Anime B", (), 2),
            DownloadNotice("Ignored", (), 0),
        ]
    )

    assert sent is True
    assert len(runner.commands) == 1
    command = runner.commands[0]
    assert command[:5] == [
        "/usr/bin/notify-send",
        "--app-name",
        "ani-tupi",
        "--icon",
        "video-x-generic",
    ]
    assert command[-3:] == [
        "--",
        "Episódios baixados",
        "Anime A — Episódios 2, 3\nAnime B — 2 episódios",
    ]


def test_default_notifier_resolves_notify_send_at_init_time(monkeypatch):
    from services.anime import airing_notifications

    monkeypatch.setattr(
        airing_notifications,
        "_find_notify_send",
        lambda _name: "/usr/bin/notify-send",
    )
    runner = RecordingRunner()
    notifier = AiringDownloadNotifier(runner=runner)

    sent = notifier.notify([DownloadNotice("Anime A", (1,), 1)])

    assert sent is True
    assert runner.commands[0][0] == "/usr/bin/notify-send"


def test_notification_skips_without_notify_send():
    runner = RecordingRunner()
    notifier = AiringDownloadNotifier(runner=runner, which=lambda _name: None)

    assert notifier.notify([DownloadNotice("Anime A", (1,), 1)]) is False
    assert runner.commands == []


def test_notification_ignores_empty_notices():
    runner = RecordingRunner()
    notifier = AiringDownloadNotifier(runner=runner, which=lambda _name: "/usr/bin/notify-send")

    assert notifier.notify([]) is False
    assert notifier.notify([DownloadNotice("Anime A", (), 0)]) is False
    assert runner.commands == []


def test_notification_handles_command_failure_and_os_error():
    failing = AiringDownloadNotifier(
        runner=RecordingRunner(returncode=1, stderr="no session bus"),
        which=lambda _name: "/usr/bin/notify-send",
    )
    assert failing.notify([DownloadNotice("Anime A", (1,), 1)]) is False

    def broken_runner(*_args, **_kwargs):
        raise OSError("notify-send disappeared")

    broken = AiringDownloadNotifier(
        runner=broken_runner, which=lambda _name: "/usr/bin/notify-send"
    )
    assert broken.notify([DownloadNotice("Anime A", (1,), 1)]) is False

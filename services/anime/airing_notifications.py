"""Desktop notifications for episodes downloaded by the airing monitor."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from utils.logging import get_logger

logger = get_logger(__name__)

__all__ = ["AiringDownloadNotifier", "DownloadNotice"]

NOTIFICATION_TITLE = "Episódios baixados"
NOTIFICATION_TIMEOUT_SECONDS = 5


def _find_notify_send(name: str) -> str | None:
    return shutil.which(name)


@dataclass(frozen=True)
class DownloadNotice:
    """One anime's newly downloaded episodes in a monitor cycle."""

    title: str
    episodes: tuple[int, ...] = ()
    count: int | None = None

    @property
    def downloaded_count(self) -> int:
        return self.count if self.count is not None else len(self.episodes)


class AiringDownloadNotifier:
    """Send one desktop notification summarizing newly downloaded episodes."""

    def __init__(
        self,
        *,
        runner: Callable[..., subprocess.CompletedProcess] | None = None,
        which: Callable[[str], str | None] | None = None,
    ) -> None:
        self.runner = runner or subprocess.run
        self.which = which or _find_notify_send

    def notify(self, notices: Sequence[DownloadNotice]) -> bool:
        """Notify about non-empty download notices; never raise to the monitor."""
        relevant = [notice for notice in notices if notice.downloaded_count > 0]
        if not relevant:
            return False
        executable = self.which("notify-send")
        if not executable:
            logger.warning(
                "notify-send não encontrado; notificação de episódios baixados ignorada."
            )
            return False
        command = [
            executable,
            "--app-name",
            "ani-tupi",
            "--icon",
            "video-x-generic",
            "--",
            NOTIFICATION_TITLE,
            _format_body(relevant),
        ]
        try:
            result = self.runner(
                command,
                capture_output=True,
                text=True,
                check=False,
                timeout=NOTIFICATION_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.warning("Falha ao enviar notificação desktop: %r", exc)
            return False
        if result.returncode != 0:
            logger.warning(
                "notify-send retornou código %s: %s",
                result.returncode,
                (result.stderr or "").strip(),
            )
            return False
        return True


def _format_body(notices: Sequence[DownloadNotice]) -> str:
    lines = []
    for notice in notices:
        if notice.episodes:
            label = "Episódio" if len(notice.episodes) == 1 else "Episódios"
            episodes = ", ".join(str(number) for number in notice.episodes)
            lines.append(f"{notice.title} — {label} {episodes}")
        else:
            noun = "episódio" if notice.downloaded_count == 1 else "episódios"
            lines.append(f"{notice.title} — {notice.downloaded_count} {noun}")
    return "\n".join(lines)

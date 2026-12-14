"""Download task state models."""

from dataclasses import dataclass

__all__ = ["DownloadTask"]


@dataclass
class DownloadTask:
    """Represents a download task with retry tracking."""

    episode_number: int
    attempts: int = 0
    max_attempts: int = 3
    candidate_index: int = 0

    def can_retry(self) -> bool:
        """Check if task can be retried."""
        return self.attempts < self.max_attempts

    def increment_attempt(self) -> None:
        """Increment attempt counter."""
        self.attempts += 1

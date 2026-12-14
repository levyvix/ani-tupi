"""Single-file transfer, validation and cleanup helpers for anime downloads."""

import ipaddress
import os
import shutil
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from models.config import settings
from utils.playback_hints import (
    DEFAULT_STREAM_USER_AGENT,
    DEFAULT_YTDL_FORMAT,
    is_anidrive_hls,
    resolve_mpv_stream_options,
)

__all__ = ["DownloadTransferMixin"]


def _log():
    from services.anime import download_service

    return download_service.logger


class DownloadTransferMixin:
    """Transfer execution and validation for anime downloads."""

    def _cleanup_partial_download(self, anime_dir: Path, episode_num: int) -> None:
        partial_dir = anime_dir / (
            f".{episode_num}.{settings.anime_download.video_format}.download"
        )
        shutil.rmtree(partial_dir, ignore_errors=True)

    def _download_single_episode_with_url(
        self,
        anime_title: str,
        anime_dir: Path,
        episode_num: int,
        url_info: tuple[str, str] | None,
        *,
        headers: dict[str, str] | None = None,
        referrer: str | None = None,
        request_timeout_seconds: float | None = None,
    ) -> tuple[bool, bool]:
        """Download a single episode with pre-fetched URL (single attempt).

        Retry logic is handled by the queue system in _download_parallel().

        Args:
            anime_title: Anime title
            anime_dir: Directory to save episode
            episode_num: Episode number
            url_info: Pre-fetched (url, source) or None

        Returns:
            Tuple of (success, is_valid)
            - success: File was created
            - is_valid: File size > 1MB (not HTML error page)
        """
        # Check if URL is available
        if not url_info:
            _log().warning(f"No URL found for {anime_title} episode {episode_num}")
            return False, False

        url, source = url_info
        file_path = anime_dir / f"{episode_num}.{settings.anime_download.video_format}"

        # Single download attempt
        try:
            download_kwargs = {}
            if headers is not None:
                download_kwargs["headers"] = headers
            if referrer is not None:
                download_kwargs["referrer"] = referrer
            if request_timeout_seconds is not None:
                download_kwargs["request_timeout_seconds"] = request_timeout_seconds
            success = self._download_file(url, file_path, **download_kwargs)
            if success:
                # Validate file
                is_valid = self._validate_file(file_path)
                if is_valid:
                    _log().debug(f"✓ Episode {episode_num}: Downloaded successfully")
                    return True, True

                _log().debug(f"⚠️  Episode {episode_num}: File invalid (too small)")
                if file_path.exists():
                    file_path.unlink()
                return False, False

            return False, False
        except (OSError, ValueError) as exc:
            _log().warning(
                "Episode %s download error for '%s': %r",
                episode_num,
                anime_title,
                exc,
                exc_info=True,
            )
            return False, False

    def _download_file(
        self,
        url: str,
        file_path: Path,
        *,
        headers: dict[str, str] | None = None,
        referrer: str | None = None,
        request_timeout_seconds: float | None = None,
    ) -> bool:
        """Download a file from URL using yt-dlp for HLS/wrapper URL support.

        Args:
            url: Download URL
            file_path: Path to save file

        Returns:
            True if download succeeded
        """
        try:
            import yt_dlp

            # Use yt-dlp to handle HLS streams, proxy URLs, and other complex formats
            # Keep the temporary directory stable so a retry can resume the
            # current HLS fragment instead of restarting the whole episode.
            temp_path = file_path.parent / f".{file_path.name}.download"
            temp_path.mkdir(parents=True, exist_ok=True)
            if any(temp_path.glob("download.*.part")) or any(temp_path.glob("download.*.ytdl")):
                _log().debug(f"Resuming partial download for {file_path.name}")

            # Configure yt-dlp to download best quality
            ydl_opts = {
                # Match MPV's streaming profile so downloads resolve the same
                # provider formats and fallbacks as playback.
                "format": DEFAULT_YTDL_FORMAT,
                "quiet": True,
                "no_warnings": True,
                "outtmpl": str(temp_path / "download.%(ext)s"),
                "merge_output_format": settings.anime_download.video_format,
                "continuedl": True,
                "overwrites": False,
                "retries": 2,
                "fragment_retries": 2,
                "file_access_retries": 1,
                "skip_unavailable_fragments": False,
            }
            # Googlevideo signatures can be bound to the address family that
            # received the URL. Use that same family for the media request;
            # never rewrite the signed `ip`, `expire`, `sig` or other query
            # parameters because doing so invalidates the provider signature.
            parsed_url = urlsplit(url)
            signed_ip = parse_qs(parsed_url.query).get("ip", [None])[0]
            if signed_ip and (parsed_url.hostname or "").endswith("googlevideo.com"):
                try:
                    if ipaddress.ip_address(signed_ip).version == 6:
                        ydl_opts["source_address"] = "::"
                    else:
                        ydl_opts["source_address"] = "0.0.0.0"
                except ValueError:
                    pass
            anidrive_hls = is_anidrive_hls(url)
            # Share MPV's source-specific referrer resolution (AniDrive token
            # embeds and the Anivideo referrer used by imagesskill HLS).
            referrer, _ = resolve_mpv_stream_options(url, referrer)
            if anidrive_hls:
                ydl_opts["extractor_args"] = {"generic": {"impersonate": ["firefox-135"]}}
                ydl_opts["hls_prefer_native"] = True
            # MPV streaming sends this UA and the source episode page as its
            # referrer. Keep signed query strings untouched: tokens, IP,
            # expiry and provider parameters are part of the URL signature.
            http_headers = {"User-Agent": DEFAULT_STREAM_USER_AGENT}
            http_headers.update(headers or {})
            if referrer:
                http_headers["Referer"] = referrer
            if anidrive_hls:
                http_headers.setdefault("Accept", "*/*")
            ydl_opts["http_headers"] = http_headers
            if request_timeout_seconds is not None:
                ydl_opts["socket_timeout"] = request_timeout_seconds

            last_progress_at = 0.0

            def log_progress(progress: dict) -> None:
                nonlocal last_progress_at
                if progress.get("status") != "downloading":
                    return
                now = time.monotonic()
                if now - last_progress_at < 10:
                    return
                last_progress_at = now
                fragment = progress.get("fragment_index")
                downloaded = progress.get("downloaded_bytes")
                total = progress.get("total_bytes") or progress.get("total_bytes_estimate")
                _log().debug(
                    f"Downloading {file_path.name}: "
                    f"fragment={fragment if fragment is not None else '?'} "
                    f"bytes={downloaded if downloaded is not None else '?'}"
                    f"/{total if total is not None else '?'}"
                )

            ydl_opts["progress_hooks"] = [log_progress]

            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([url])

            # Find the completed file and ignore yt-dlp resume metadata/partials.
            downloaded_files = [
                path
                for path in temp_path.glob("download.*")
                if path.is_file() and not path.name.endswith((".part", ".ytdl"))
            ]
            if not downloaded_files:
                _log().error(f"No file downloaded for {url}")
                return False

            downloaded_file = downloaded_files[0]

            # Publish with a same-filesystem replace. Validation remains in
            # _download_single_episode_with_url for compatibility with the
            # existing service contract and tests.
            os.replace(downloaded_file, file_path)
            shutil.rmtree(temp_path, ignore_errors=True)

            return True
        except Exception as exc:
            parsed_url = urlsplit(url)
            safe_url = f"{parsed_url.scheme}://{parsed_url.netloc}/[redacted]"
            safe_error = str(exc).replace(url, safe_url)
            _log().error(
                "Failed to download %s: %s (%s)",
                safe_url,
                safe_error,
                type(exc).__name__,
                exc_info=True,
            )
            return False

    def _validate_file(self, file_path: Path) -> bool:
        """Validate downloaded file is not corrupt.

        Args:
            file_path: Path to file to validate

        Returns:
            True if file is valid (size > 1MB)
        """
        if not file_path.exists():
            return False

        file_size_mb = file_path.stat().st_size / (1024 * 1024)
        if file_size_mb < 1.0:
            _log().warning(f"File too small ({file_size_mb:.1f}MB): {file_path}")
            return False

        return True

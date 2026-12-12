"""Regression tests for ``mask_sensitive_data``.

The helper redacts credentials that leak into log messages, so these tests pin
the guarantees callers rely on: known secret shapes are replaced by their mask
placeholder and non-string input is handed back untouched.
"""

import pytest

from utils.logging import mask_sensitive_data


class TestMaskSensitiveData:
    """Masking behaviour for passwords, tokens, API keys and safe input."""

    def test_masks_password_value(self):
        """A ``password=`` field keeps the key and masks the secret."""
        masked = mask_sensitive_data("password=hunter2")

        assert masked == "password=[MASKED_PASSWORD]"

    def test_masks_long_token_value(self):
        """A long ``token=`` value ends up behind the cookie placeholder.

        The generic ``token=`` rule rewrites the value first, then the trailing
        cookie rule masks that placeholder, so the observable result uses
        ``[MASKED_COOKIE]`` rather than ``[MASKED_TOKEN]``.
        """
        token = "abcdefghijklmnopqrstuvwxyz"
        masked = mask_sensitive_data(f"token={token}")

        assert masked == "token=[MASKED_COOKIE]"
        assert token not in masked

    def test_masks_sk_prefixed_api_key(self):
        """An ``sk-`` prefixed key is replaced by the API key placeholder."""
        api_key = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2"
        masked = mask_sensitive_data(api_key)

        assert masked == "[MASKED_API_KEY]"
        assert api_key not in masked

    @pytest.mark.parametrize(
        ("message", "secret", "placeholder"),
        [
            ("Bearer abcdefghijklmnopqrstuvwxyz", "abcdefghijklmnopqrstuvwxyz", "[MASKED_TOKEN]"),
            (
                "Authorization: abcdefghijklmnopqrstuvwxyz",
                "abcdefghijklmnopqrstuvwxyz",
                "[MASKED_TOKEN]",
            ),
            ("X-API-Key: abc.def!ghi", "abc.def!ghi", "[MASKED_KEY]"),
            (
                "X-Auth-Token: abcdefghijklmnopqrstuvwxyz",
                "abcdefghijklmnopqrstuvwxyz",
                "[MASKED_COOKIE]",
            ),
            (
                "sessionid=abcdefghijklmnopqrstuvwxyz",
                "abcdefghijklmnopqrstuvwxyz",
                "[MASKED_COOKIE]",
            ),
            (
                "auth_token=abcdefghijklmnopqrstuvwxyz",
                "abcdefghijklmnopqrstuvwxyz",
                "[MASKED_COOKIE]",
            ),
            ("pwd=hunter2", "hunter2", "[MASKED_PASSWORD]"),
            ("passwd=hunter2", "hunter2", "[MASKED_PASSWORD]"),
            ('email: "user@example.com"', "user@example.com", "[MASKED_EMAIL]"),
            ("phone: +1 (555) 123-4567", "+1 (555) 123-4567", "[MASKED_PHONE]"),
            ("mobile: +1 555 123 4567", "+1 555 123 4567", "[MASKED_PHONE]"),
        ],
    )
    def test_masks_known_secret_shapes(self, message, secret, placeholder):
        """Known credential shapes lose the secret and gain their mask."""
        masked = mask_sensitive_data(message)

        assert masked != message
        assert placeholder in masked
        assert secret not in masked

    def test_non_string_input_is_returned_unchanged(self):
        """Non-string values pass through so callers can keep logging them."""
        # The runtime guard is wider than the ``str -> str`` annotation on
        # purpose: log records may still carry ``None`` or other payloads.
        assert mask_sensitive_data(None) is None  # type: ignore[arg-type]

    def test_string_without_secret_is_unchanged(self):
        """A message with nothing sensitive is not rewritten."""
        message = "Starting episode 3 of Dandadan"

        assert mask_sensitive_data(message) == message

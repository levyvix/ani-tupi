"""Regression tests for ``mask_sensitive_data``.

The helper redacts credentials that leak into log messages, so these tests pin
the guarantees callers rely on: known secret shapes are replaced by their mask
placeholder and non-string input is handed back untouched.
"""

from utils.logging import mask_sensitive_data


class TestMaskSensitiveData:
    """Masking behaviour for passwords, tokens, API keys and safe input."""

    def test_masks_password_value(self):
        """A ``password=`` field keeps the key and masks the secret."""
        masked = mask_sensitive_data("password=hunter2")

        assert "[MASKED_PASSWORD]" in masked
        assert "hunter2" not in masked

    def test_masks_long_token_value(self):
        """A long ``token=`` value does not survive masking."""
        token = "abcdefghijklmnopqrstuvwxyz"
        masked = mask_sensitive_data(f"token={token}")

        assert token not in masked

    def test_masks_sk_prefixed_api_key(self):
        """An ``sk-`` prefixed key is replaced by the API key placeholder."""
        api_key = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2"
        masked = mask_sensitive_data(api_key)

        assert "[MASKED_API_KEY]" in masked
        assert api_key not in masked

    def test_non_string_input_is_returned_unchanged(self):
        """Non-string values pass through so callers can keep logging them."""
        assert mask_sensitive_data(None) is None

    def test_string_without_secret_is_unchanged(self):
        """A message with nothing sensitive is not rewritten."""
        message = "Starting episode 3 of Dandadan"

        assert mask_sensitive_data(message) == message

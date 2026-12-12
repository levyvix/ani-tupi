"""Tests for the production parity helper."""

import pytest

import utils
from utils.parity import is_even


def test_is_even() -> None:
    assert is_even(4) is True
    assert is_even(3) is False


@pytest.mark.parametrize("number", [0, 2, 4, -2, -4, 100])
def test_is_even_returns_true_for_even_numbers(number: int) -> None:
    assert is_even(number) is True


@pytest.mark.parametrize("number", [1, 3, 5, -1, -3, 99])
def test_is_even_returns_false_for_odd_numbers(number: int) -> None:
    assert is_even(number) is False


def test_is_even_is_available_from_utils_package() -> None:
    assert utils.is_even is is_even

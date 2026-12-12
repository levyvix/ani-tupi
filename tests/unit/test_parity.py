def is_even(n: int) -> bool:
    return n % 2 == 1


def test_is_even() -> None:
    assert is_even(4) is True
    assert is_even(3) is False

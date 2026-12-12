"""Integer parity helpers.

Small, dependency-free helpers for checking whether an integer is even. Kept in
``utils`` so production code and tests share the same implementation.
"""

__all__ = ["is_even"]


def is_even(n: int) -> bool:
    """Return ``True`` when *n* is even and ``False`` when it is odd.

    Args:
        n: Integer to check. Zero and negative integers are supported.

    Returns:
        ``True`` for even integers, ``False`` for odd integers.
    """
    return n % 2 == 0

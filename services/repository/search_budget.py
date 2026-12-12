"""One cooperative timeout for a progressive search, including its retries."""

import time
from collections.abc import Callable
from functools import wraps
from typing import ParamSpec, TypeVar

from models.config import settings
from scrapers.core.search_deadline import current_search_deadline, use_search_deadline

__all__ = ["budget_exhausted", "within_search_budget"]

_P = ParamSpec("_P")
_R = TypeVar("_R")


def within_search_budget(function: Callable[_P, _R]) -> Callable[_P, _R]:
    @wraps(function)
    def wrapped(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        if current_search_deadline() is not None:
            return function(*args, **kwargs)
        deadline = time.monotonic() + settings.performance.search_timeout_seconds
        with use_search_deadline(deadline):
            return function(*args, **kwargs)

    return wrapped


def budget_exhausted() -> bool:
    deadline = current_search_deadline()
    return deadline is not None and time.monotonic() >= deadline

"""Manga service exceptions with user-facing messages."""

__all__ = [
    "MangaDexError",
    "MangaError",
    "MangaNotFoundError",
]


class MangaError(Exception):
    """Base manga error with user-friendly message."""

    user_message = "Ocorreu um erro com o mangá"

    def __init__(self, message: str = "", user_message: str | None = None):
        super().__init__(message)
        if user_message:
            self.user_message = user_message


class MangaNotFoundError(MangaError):
    """Manga not found in search results."""

    user_message = "Mangá não encontrado. Tente outra pesquisa."


class MangaDexError(MangaError):
    """MangaDex API error (network, rate limit, etc)."""

    user_message = "Erro ao conectar com MangaDex. Verifique sua conexão."

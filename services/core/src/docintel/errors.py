class PermanentError(Exception):
    """Never retried."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class TransientError(Exception):
    """Retried: 5 attempts, backoff 2s x2."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)

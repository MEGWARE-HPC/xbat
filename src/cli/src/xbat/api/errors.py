class AccessTokenError(Exception):

    def __init__(self, reason: str, no_credentials: bool = True) -> None:
        super().__init__(reason)
        self.no_credentials = no_credentials


class InsufficientPermissionsError(Exception):

    def __init__(self, reason: str = "Insufficient permissions") -> None:
        super().__init__(reason)

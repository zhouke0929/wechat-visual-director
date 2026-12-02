"""A host can repair a decision at this path without creating another task."""


class BriefDecisionError(ValueError):
    def __init__(self, path: str, message: str) -> None:
        self.path = path
        self.message = message
        super().__init__(f"{path}: {message}")

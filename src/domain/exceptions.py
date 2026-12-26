class DomainException(Exception):
    """Base class for all domain exceptions."""
    pass

class InvalidInputError(DomainException):
    """The request cannot be saved. The message is shown to the user as it is."""


class ResourceInUseError(DomainException):
    """Raised when a resource cannot be deleted because it is still in use (foreign key constraint)."""
    def __init__(self, message: str, detail: str | None = None):
        super().__init__(message)
        self.detail = detail

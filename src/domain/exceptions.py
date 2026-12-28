class DomainException(Exception):
    """Base class for all domain exceptions."""
    pass

class InvalidInputError(DomainException):
    """The request cannot be saved. The message is shown to the user as it is."""

class ChangedMeanwhileError(DomainException):
    """Somebody saved this after the user opened it, so saving now would undo their work without a word."""


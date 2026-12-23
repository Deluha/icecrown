"""The exception hierarchy: every error the library raises derives from `IcecrownError`."""


class IcecrownError(Exception):
    """Base class of every error that Project Icecrown raises."""


class UnsupportedDataError(IcecrownError):
    """The data holds something that cannot be fingerprinted."""


class DeclaredSchemaError(IcecrownError):
    """A column does not fit the type that the schema declares for it."""

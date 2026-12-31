"""The exception hierarchy: every error the library raises derives from `IcecrownError`."""


class IcecrownError(Exception):
    """Base class of every error that Project Icecrown raises."""


class UnsupportedDataError(IcecrownError):
    """The data holds something that cannot be fingerprinted."""


class DeclaredSchemaError(IcecrownError):
    """The schema declares an unsupported type, or one that its column does not fit."""


class OptionError(IcecrownError):
    """A capture option is invalid, or conflicts with another."""


class BaselineFormatError(IcecrownError):
    """A baseline file cannot be read as the store format describes it."""


class SnapshotNameError(IcecrownError):
    """The name of a snapshot is not valid."""


class BaselineExistsError(IcecrownError):
    """A snapshot already has a baseline."""


class BaselineNotFoundError(IcecrownError):
    """A snapshot has no baseline."""


class ConfigError(IcecrownError):
    """What names a source, such as its reference, is malformed or incomplete."""


class SourceError(IcecrownError):
    """A source, such as a file, cannot be read."""


class FrozenCopyError(IcecrownError):
    """A frozen copy cannot be written, or cannot be trusted when read."""

"""Exceptions and warnings shared across arkiv."""


class ArkivWarning(UserWarning):
    """A recoverable problem found while reading an archive: the archive is
    still read, but something in it is not what a writer would produce."""

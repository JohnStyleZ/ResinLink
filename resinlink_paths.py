"""Writable per-user runtime paths, independent of the executable location."""
from pathlib import Path
from PySide6.QtCore import QStandardPaths


def default_data_dir():
    root = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
    if not root:
        raise OSError('Windows did not provide a writable user application-data location.')
    return Path(root) / 'ResinLink' / 'data'


def default_download_dir(data_dir):
    root = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
    return (Path(root) if root else Path(data_dir).parent) / 'ResinLink Downloads'

"""Local history: snapshots of files, kept in the project or in the user data folder.

See docs/dev/local-history.md.
"""

from untitled3000.services.local_history.service import LocalHistory, history_dir
from untitled3000.services.local_history.store import (
    DeletedFile,
    Entry,
    ProjectStore,
    PruneResult,
    SnapshotId,
    StoreStats,
)

__all__ = [
    "DeletedFile",
    "Entry",
    "LocalHistory",
    "ProjectStore",
    "PruneResult",
    "SnapshotId",
    "StoreStats",
    "history_dir",
]

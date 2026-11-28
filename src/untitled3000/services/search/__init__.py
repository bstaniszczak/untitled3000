"""Find in files: ``rg --json`` backend with a pure-Python fallback. See ``service.py``."""

from untitled3000.services.search.model import (
    LineMatch,
    SearchError,
    SearchQuery,
    SearchScope,
    SearchSummary,
    SubMatch,
)
from untitled3000.services.search.service import find_in_files

__all__ = [
    "LineMatch",
    "SearchError",
    "SearchQuery",
    "SearchScope",
    "SearchSummary",
    "SubMatch",
    "find_in_files",
]

"""Forge service: code review hosting (GitHub pull requests via ``gh``, GitLab merge
requests via ``glab``) behind one provider interface.

wx-free; everything runs on the AsyncRuntime loop. See ``docs/dev/forge.md``.
"""

from untitled3000.services.forge.config import ForgeSettings, settings_from
from untitled3000.services.forge.errors import (
    BranchNotPushed,
    ForgeAuthError,
    ForgeDisabled,
    ForgeError,
    ForgeException,
    ForgeNotFound,
    ForgeNotLoggedIn,
    ForgePermissionError,
    ForgeRateLimited,
    ForgeTimeout,
    ForgeToolNotFound,
    ForgeUnsupported,
    ForgeValidationError,
    NoForgeRemote,
    NotInDiff,
)
from untitled3000.services.forge.github import GitHubRepo
from untitled3000.services.forge.gitlab import GitLabRepo
from untitled3000.services.forge.models import (
    AuthStatus,
    ChangedFile,
    ChangeRequest,
    CheckRun,
    ChecksSummary,
    Comment,
    CreateResult,
    DiffPosition,
    LineEdit,
    Page,
    PendingReview,
    Review,
    Reviewer,
    ReviewThread,
    Suggestion,
    ThreadLocation,
)
from untitled3000.services.forge.patch import PatchThread, place_threads, position_from_patch
from untitled3000.services.forge.provider import BranchInfo, ForgeRepo, position_from_diff
from untitled3000.services.forge.remotes import RepoRef, detect_repo, parse_remote_url
from untitled3000.services.forge.runner import ForgeCli
from untitled3000.services.forge.service import ForgeService
from untitled3000.services.forge.suggestions import parse_suggestions

__all__ = [
    "AuthStatus",
    "BranchInfo",
    "BranchNotPushed",
    "ChangeRequest",
    "ChangedFile",
    "CheckRun",
    "ChecksSummary",
    "Comment",
    "CreateResult",
    "DiffPosition",
    "ForgeAuthError",
    "ForgeCli",
    "ForgeDisabled",
    "ForgeError",
    "ForgeException",
    "ForgeNotFound",
    "ForgeNotLoggedIn",
    "ForgePermissionError",
    "ForgeRateLimited",
    "ForgeRepo",
    "ForgeService",
    "ForgeSettings",
    "ForgeTimeout",
    "ForgeToolNotFound",
    "ForgeUnsupported",
    "ForgeValidationError",
    "GitHubRepo",
    "GitLabRepo",
    "LineEdit",
    "NoForgeRemote",
    "NotInDiff",
    "Page",
    "PatchThread",
    "PendingReview",
    "RepoRef",
    "Review",
    "ReviewThread",
    "Reviewer",
    "Suggestion",
    "ThreadLocation",
    "detect_repo",
    "parse_remote_url",
    "parse_suggestions",
    "place_threads",
    "position_from_diff",
    "position_from_patch",
    "settings_from",
]

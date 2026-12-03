"""Whether the viewer may approve a change request, and if not, why (pure; no I/O).

Used before asking (the Submit Review dialog disables **Approve** with the reason) and after a
host refused an approval (the error names the real cause instead of guessing). The inputs are
the ``viewer_*`` fields of :class:`~untitled3000.services.forge.models.ChangeRequest`, all
``None`` when the host did not tell (list entries, hosts that do not say): then nothing is
blocked and the host decides.

GitHub only says the viewer wrote the pull request (an author cannot approve their own);
approving again is allowed, so ``viewer_has_approved`` never blocks there.
"""

from __future__ import annotations

from untitled3000.services.forge.models import ChangeRequest


def approval_blocker(cr: ChangeRequest) -> str:
    """Why the viewer cannot approve ``cr`` ("" = they can, or it is not known)."""
    noun = "merge request" if cr.provider == "gitlab" else "pull request"
    if cr.state != "open":
        return f"The {noun} is {cr.state}"
    if cr.provider == "gitlab" and cr.viewer_has_approved:
        return "You have already approved it"
    if cr.viewer_can_approve is False:
        # authors may approve in some GitLab projects: only the host's "no" makes it the cause
        if cr.viewer_is_author:
            return f"You are the author of this {noun}"
        if cr.viewer_is_author is False:
            return "You are not among the eligible approvers"
        host = "GitLab" if cr.provider == "gitlab" else "GitHub"
        return f"{host} does not let you approve this {noun}"
    return ""

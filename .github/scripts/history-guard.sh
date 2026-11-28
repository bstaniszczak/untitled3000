#!/usr/bin/env bash
# History guard for CI: every commit reachable from HEAD (the whole history — the repository
# is small, and this also covers new branches and forced pushes) must carry no attribution
# trailer / tool footer (.githooks/check-attribution, full message, line by line) and must not
# be authored or committed as noreply@anthropic.com. On a pull request the PR body is checked
# too (PR_BODY).
set -euo pipefail

check=".githooks/check-attribution"
bad=0
# computed up front: a failing `git rev-list` must fail the job (inside a process substitution
# it would be ignored and the guard would report a clean history)
commits=$(git rev-list HEAD)
[[ -n "$commits" ]] || { echo "::error::no commits to check"; exit 1; }

while read -r sha; do
    if ! offending=$(git log -1 --format=%B "$sha" | sh "$check"); then
        echo "::error::commit ${sha:0:12} carries an attribution trailer / tool footer:"
        printf '%s\n' "$offending"
        bad=1
    fi
    emails=$(git log -1 --format='%ae%n%ce' "$sha")
    if printf '%s\n' "$emails" | grep -qix 'noreply@anthropic\.com'; then
        echo "::error::commit ${sha:0:12} is authored or committed as noreply@anthropic.com"
        bad=1
    fi
done <<< "$commits"

if [[ -n "${PR_BODY:-}" ]]; then
    if ! offending=$(printf '%s\n' "$PR_BODY" | sh "$check"); then
        echo "::error::the pull request description carries an attribution footer:"
        printf '%s\n' "$offending"
        bad=1
    fi
fi

if [[ $bad -ne 0 ]]; then
    echo "History guard failed: no co-authors or attribution trailers in this repository."
    exit 1
fi
echo "History guard: $(git rev-list --count HEAD) commits clean."

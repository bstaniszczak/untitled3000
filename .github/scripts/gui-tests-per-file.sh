#!/usr/bin/env bash
# The GUI tests on Linux, one process (and one Xvfb) per test file.
#
# One process running all of them crashed inside GTK (SIGSEGV) after ~150-200 windows, each
# time in another test; every file passes on its own (docs/dev/packaging.md: the same seen
# on WSLg). A crash now fails only its file, and the summary names it with the exit code
# (139 = SIGSEGV). Exit code 5 (no GUI test in the file) is not a failure.
set -u
failed=()
for f in tests/ui/test_*.py; do
    echo "::group::$f"
    dbus-run-session -- xvfb-run -a -s "-screen 0 1920x1080x24" uv run pytest -m gui "$f"
    rc=$?
    echo "::endgroup::"
    if [ "$rc" -ne 0 ] && [ "$rc" -ne 5 ]; then
        failed+=("$f (exit $rc)")
        echo "::error file=$f::GUI tests failed (exit $rc)"
    fi
done
if [ "${#failed[@]}" -gt 0 ]; then
    printf 'Failed GUI test files:\n'
    printf '  %s\n' "${failed[@]}"
    exit 1
fi
echo "All GUI test files passed."

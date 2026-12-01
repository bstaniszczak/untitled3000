r"""Running git safely in a folder that is not trusted (:mod:`untitled3000.core.trust`).

A repository's own configuration (``.git/config``, ``.git/config.worktree`` and the files
they include) and its hooks come with the folder. In a folder someone else made they can
make even a plain ``git status`` start a program: ``core.fsmonitor``, a clean filter named
by ``.gitattributes``, a hook in ``.git/hooks`` … The git runner therefore runs every
command for an untrusted folder with **overrides** — configuration of the *command* scope
(``GIT_CONFIG_COUNT`` / ``GIT_CONFIG_KEY_n`` / ``GIT_CONFIG_VALUE_n``: above the repository's
files, and inherited by the git processes git, ``gh`` and ``glab`` start themselves, also
inside submodules) — plus a few command-line flags (:func:`untrusted_args`).

Measured with Git for Windows 2.55 (a marker program per key; ``tests/core/test_git_safety.py``
and ``tests/services/git/test_git_untrusted.py`` keep the important ones):

* always (:data:`FIXED`): ``core.fsmonitor=false`` (status, diff, ls-files, add, blame run
  the monitor), ``core.hooksPath`` = the user's own (global / system) value, else
  ``/dev/null`` (no hook of the repository runs: ``post-index-change``,
  ``reference-transaction`` on every ref update, commit hooks …),
  ``protocol.ext.allow=never`` (``ext::`` remotes run a command),
  ``protocol.file.allow=never`` (a remote that is a local folder runs *that* repository's
  hooks on push), ``submodule.recurse=false``, ``fetch.recurseSubmodules=false``,
  ``push.recurseSubmodules=no``, ``status.submoduleSummary=false``,
  ``log.showSignature=false`` (``git log`` would run ``gpg.program``);
* when the repository's own files set them (:func:`untrusted_overrides`), the user's own
  value again, else a neutral one: ``filter.<x>.clean`` / ``smudge`` / ``process`` → empty
  (an empty filter command is no filter) and ``filter.<x>.required=false``;
  ``diff.external``, ``diff.<x>.command``, ``diff.<x>.textconv``, ``merge.<x>.driver`` →
  empty (with :func:`untrusted_args`' ``--no-ext-diff`` / ``--no-textconv`` they are not
  even looked at; an empty merge driver is the normal text merge); ``credential.helper``
  (and ``credential.<url>.helper``) → the list is reset and only the user's own helpers are
  added again; ``core.sshCommand`` → ``ssh``; ``core.askPass`` → empty;
  ``gpg.program`` / ``gpg.<format>.program`` → ``gpg`` / ``gpgsm`` / ``ssh-keygen``;
  ``gpg.ssh.defaultKeyCommand``, ``core.alternateRefsCommand``, ``trailer.<x>.command`` /
  ``cmd`` → empty; ``sequence.editor`` → ``:``; ``protocol.allow`` → ``user``,
  ``protocol.<other>.allow`` → ``never``;
* ``core.gitProxy`` takes the *first* match, so a command-scope value cannot replace the
  repository's: ``GIT_PROXY_COMMAND`` set to empty wins over it (:func:`untrusted_env`);
* ``remote.<x>.uploadpack`` / ``receivepack`` also take the first value: they matter only
  for local remotes (``protocol.file.allow=never``), and fetch / pull / push get
  ``--upload-pack`` / ``--receive-pack`` anyway.

Pure functions, no I/O: the runner lists the configuration
(:data:`LIST_ARGS`, parsed by :func:`parse_config_list`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

#: ``git <LIST_ARGS>``: every configuration entry with its scope, NUL separated (git 2.26+).
LIST_ARGS: tuple[str, ...] = ("config", "--list", "--show-scope", "-z")
#: Fallback for older git (no ``--show-scope``): the repository's own entries only.
LIST_LOCAL_ARGS: tuple[str, ...] = ("config", "--local", "--includes", "--list", "-z")

#: Scopes whose files belong to the user (anything else came with the folder).
USER_SCOPES = frozenset({"system", "global", "command"})

HOOKS_OFF = "/dev/null"  # a hooks folder that never holds a hook (Windows git maps it too)

#: Overrides of every command in an untrusted folder (``core.hooksPath`` is added by
#: :func:`untrusted_overrides`: the user's own value wins).
FIXED: tuple[tuple[str, str], ...] = (
    ("core.fsmonitor", "false"),
    ("protocol.ext.allow", "never"),
    ("protocol.file.allow", "never"),
    ("submodule.recurse", "false"),
    ("fetch.recurseSubmodules", "false"),
    ("push.recurseSubmodules", "no"),
    ("status.submoduleSummary", "false"),
    ("log.showSignature", "false"),
)

#: Keys (lower-case section and name, ``*`` = any subsection) that make git run a program,
#: with the neutral value used when the user has none of their own.
_NEUTRAL: tuple[tuple[str, str], ...] = (
    ("filter.*.clean", ""),
    ("filter.*.smudge", ""),
    ("filter.*.process", ""),
    ("diff.external", ""),
    ("diff.*.command", ""),
    ("diff.*.textconv", ""),
    ("merge.*.driver", ""),
    ("core.sshcommand", "ssh"),
    ("core.askpass", ""),
    ("core.alternaterefscommand", ""),
    ("gpg.program", "gpg"),
    ("gpg.openpgp.program", "gpg"),
    ("gpg.x509.program", "gpgsm"),
    ("gpg.ssh.program", "ssh-keygen"),
    ("gpg.ssh.defaultkeycommand", ""),
    ("trailer.*.command", ""),
    ("trailer.*.cmd", ""),
    ("sequence.editor", ":"),
    ("protocol.allow", "user"),
)
_SAFE_PROTOCOLS = frozenset({"http", "https", "ssh", "git"})


@dataclass(frozen=True, slots=True)
class ConfigEntry:
    scope: str  # "system" | "global" | "local" | "worktree" | "command" | ""
    key: str  # as git prints it: section and name lower case, subsection as written
    value: str | None  # None: a key without "=" (boolean true)


def parse_config_list(data: bytes, *, scope: str = "") -> list[ConfigEntry]:
    """Entries of ``git config --list -z`` output: ``[scope NUL] key LF value NUL`` (with
    :data:`LIST_ARGS`), or ``key LF value NUL`` with a fixed ``scope`` (:data:`LIST_LOCAL_ARGS`).
    A key without a value has no LF."""
    parts = data.decode("utf-8", "replace").split("\0")
    if parts and parts[-1] == "":
        parts.pop()
    out: list[ConfigEntry] = []
    i = 0
    while i < len(parts):
        if scope:
            sc, item = scope, parts[i]
            i += 1
        else:
            if i + 1 >= len(parts):
                break
            sc, item = parts[i], parts[i + 1]
            i += 2
        key, nl, value = item.partition("\n")
        if key:
            out.append(ConfigEntry(sc, key, value if nl else None))
    return out


def _split(key: str) -> tuple[str, str, str]:
    """``(section, subsection, name)``; section and name lower case."""
    first, _, rest = key.partition(".")
    sub, _, name = rest.rpartition(".")
    return first.lower(), sub, name.lower()


def _norm(key: str) -> str:
    sec, sub, name = _split(key)
    return f"{sec}.{sub}.{name}" if sub else f"{sec}.{name}"


def _pattern_of(key: str) -> tuple[str, str] | None:
    """The :data:`_NEUTRAL` entry that ``key`` matches."""
    sec, sub, name = _split(key)
    for pattern, neutral in _NEUTRAL:
        psec, _, prest = pattern.partition(".")
        if psec != sec:
            continue
        if "." in prest:
            psub, _, pname = prest.rpartition(".")
            if pname == name and (psub == sub.lower() or (psub == "*" and sub)):
                return pattern, neutral
        elif not sub and prest == name:
            return pattern, neutral
    return None


def _user(entries: Sequence[ConfigEntry]) -> list[ConfigEntry]:
    return [e for e in entries if e.scope in USER_SCOPES]


def _theirs(entries: Sequence[ConfigEntry]) -> list[ConfigEntry]:
    return [e for e in entries if e.scope not in USER_SCOPES]


def untrusted_overrides(entries: Sequence[ConfigEntry] | None) -> list[tuple[str, str]]:
    """The ``(key, value)`` overrides for a repository in an untrusted folder (see the
    module docs). ``entries``: its configuration listing; None = it could not be listed
    (only the fixed overrides)."""
    entries = list(entries or ())
    mine, theirs = _user(entries), _theirs(entries)
    out: list[tuple[str, str]] = list(FIXED)
    hooks = [e.value for e in mine if _norm(e.key) == "core.hookspath" and e.value]
    out.append(("core.hooksPath", hooks[-1] if hooks else HOOKS_OFF))

    done: set[str] = set()
    helpers_reset = False
    for e in theirs:
        k = _norm(e.key)
        if k in done:
            continue
        sec, sub, name = _split(e.key)
        if sec == "credential" and name == "helper":
            if not helpers_reset:
                helpers_reset = True
                # an empty value resets the whole list (also credential.<url>.helper);
                # then only the user's own helpers, in their order
                out.append(("credential.helper", ""))
                out += [
                    (u.key, u.value or "")
                    for u in mine
                    if _split(u.key)[0] == "credential" and _split(u.key)[2] == "helper"
                ]
            done.add(k)
            continue
        if sec == "protocol" and name == "allow" and sub:
            done.add(k)
            if sub.lower() in _SAFE_PROTOCOLS or sub.lower() in ("ext", "file"):
                continue  # their defaults are safe; ext / file are FIXED
            own = [u.value for u in mine if _norm(u.key) == k]
            out.append((e.key, own[-1] or "never" if own else "never"))
            continue
        if sec == "filter" and sub and name in ("clean", "smudge", "process", "required"):
            done.add(k)
            for n in ("clean", "smudge", "process"):
                key = f"filter.{sub}.{n}"
                done.add(_norm(key))
                own = [u.value for u in mine if _norm(u.key) == _norm(key)]
                out.append((key, own[-1] or "" if own else ""))
            own_req = [u.value for u in mine if _norm(u.key) == _norm(f"filter.{sub}.required")]
            out.append((f"filter.{sub}.required", own_req[-1] or "false" if own_req else "false"))
            done.add(_norm(f"filter.{sub}.required"))
            continue
        match = _pattern_of(e.key)
        if match is None:
            continue
        done.add(k)
        own = [u.value for u in mine if _norm(u.key) == k]
        out.append((e.key, (own[-1] or "") if own else match[1]))
    return out


def untrusted_env(
    entries: Sequence[ConfigEntry] | None, environ: Mapping[str, str]
) -> dict[str, str]:
    """Variables (besides the overrides) for an untrusted repository: an empty
    ``GIT_PROXY_COMMAND`` when its files set ``core.gitProxy`` (the first match would win
    over any override) and the environment does not set it already."""
    if "GIT_PROXY_COMMAND" in environ:
        return {}
    if any(_norm(e.key) == "core.gitproxy" for e in _theirs(entries or ())):
        return {"GIT_PROXY_COMMAND": ""}
    return {}


def config_env(pairs: Sequence[tuple[str, str]], base: Mapping[str, str]) -> dict[str, str]:
    """``pairs`` as ``GIT_CONFIG_COUNT`` / ``GIT_CONFIG_KEY_n`` / ``GIT_CONFIG_VALUE_n``
    entries appended after those already in ``base`` (they stay). Empty for no pairs."""
    if not pairs:
        return {}
    try:
        n = int(base.get("GIT_CONFIG_COUNT", "0") or 0)
    except ValueError:
        n = 0
    out: dict[str, str] = {}
    for i, (k, v) in enumerate(pairs):
        out[f"GIT_CONFIG_KEY_{n + i}"] = k
        out[f"GIT_CONFIG_VALUE_{n + i}"] = v
    out["GIT_CONFIG_COUNT"] = str(n + len(pairs))
    return out


#: Flags added right after the subcommand in an untrusted folder.
_FLAGS: Mapping[str, tuple[str, ...]] = {
    "status": ("--ignore-submodules=dirty",),
    "diff": ("--no-ext-diff", "--no-textconv", "--ignore-submodules=dirty"),
    "log": ("--no-ext-diff", "--no-textconv"),
    "show": ("--no-ext-diff", "--no-textconv"),
    "blame": ("--no-textconv",),
    "fetch": ("--no-recurse-submodules", "--upload-pack=git-upload-pack"),
    "pull": ("--no-recurse-submodules", "--upload-pack=git-upload-pack"),
    "push": ("--recurse-submodules=no", "--receive-pack=git-receive-pack"),
}


def untrusted_args(args: Sequence[str]) -> list[str]:
    """``args`` (``[subcommand, …]``) with the flags an untrusted folder needs: no external
    diff / textconv program, no look into submodules' work trees (their own configuration
    is not checked), no submodule recursion and the standard upload / receive programs on
    fetch / pull / push."""
    if not args:
        return list(args)
    extra = [f for f in _FLAGS.get(args[0], ()) if f not in args[1:]]
    return [args[0], *extra, *args[1:]]

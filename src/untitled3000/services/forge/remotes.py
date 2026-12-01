"""Which code review host a repository lives on, from its git remote URLs (pure, no I/O).

URL forms (all with or without ``.git`` and a trailing ``/``):

* ``https://host[:port]/owner/repo`` (``http://`` too; ``user[:password]@`` is dropped),
* ``ssh://[user@]host[:port]/owner/repo``, ``git+ssh://…``, ``git://host/owner/repo``,
* scp-like ``[user@]host:owner/repo`` (``git@github.com:owner/repo.git``).

Local paths (``C:/x``, ``/srv/repo``, ``file://``, ``\\\\server\\share``) are not remotes of a
host. GitLab paths may be nested groups (``group/sub/project``); GitHub paths are exactly
``owner/repo``.

Hosts: ``github.com`` (``ssh.github.com`` is its SSH-over-443 alias) and the GitHub
Enterprise hosts of ``forge.github_hosts`` → GitHub; ``gitlab.com`` (``altssh.gitlab.com``)
and the hosts of ``forge.gitlab_hosts`` → GitLab. Without a setting, a host whose first
label is ``github`` / ``gitlab`` (``gitlab.example.com``) is taken as that kind too.
Settings entries may be written as URLs (``https://git.example.com/``): only the host name
(and a non-default port) counts. SSH host aliases from ``~/.ssh/config`` are not resolved:
add the alias itself to the setting.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

from untitled3000.services.forge.models import ProviderKind

_SCP_RE = re.compile(r"^(?:(?P<user>[^@/]+)@)?(?P<host>[^:/\\]+):(?P<path>[^\\].*)$")
_HOST_ALIASES = {"ssh.github.com": "github.com", "altssh.gitlab.com": "gitlab.com"}


@dataclass(frozen=True, slots=True)
class RemoteUrl:
    host: str  # lower-case host name, no port
    path: str  # "owner/repo", "group/sub/project" (no ".git", no slashes around)
    scheme: str  # "https", "http", "ssh", "git"
    port: int | None = None

    @property
    def web_host(self) -> str:
        """Host for the CLI's ``--hostname`` (with the port of an HTTPS remote)."""
        if self.port and self.scheme in ("https", "http") and self.port not in (80, 443):
            return f"{self.host}:{self.port}"
        return self.host


@dataclass(frozen=True, slots=True)
class RepoRef:
    """One repository on a code review host."""

    provider: ProviderKind
    host: str  # "github.com", "gitlab.example.com" (as passed to --hostname)
    path: str  # "owner/repo" / "group/sub/project"
    remote: str = ""  # name of the git remote it was found on
    url: str = ""  # that remote's URL

    @property
    def owner(self) -> str:
        """GitHub owner / GitLab namespace (``group/sub``)."""
        return self.path.rsplit("/", 1)[0]

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    @property
    def is_default_host(self) -> bool:
        return self.host in ("github.com", "gitlab.com")

    @property
    def gh_repo(self) -> str:
        """``-R`` argument for gh: ``owner/repo`` or ``host/owner/repo``."""
        return self.path if self.host == "github.com" else f"{self.host}/{self.path}"

    @property
    def project_id(self) -> str:
        """GitLab REST project id: the URL-encoded full path (``group%2Fsub%2Fproject``)."""
        return quote(self.path, safe="")

    @property
    def web_url(self) -> str:
        return f"https://{self.host}/{self.path}"


_USERINFO_RE = re.compile(r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)(?P<info>[^/@\s]*)@")


def redact_url(text: str) -> str:
    """``text`` (a remote URL, or a message holding URLs) without credentials, for logs
    and messages: ``https://user:token@host`` → ``https://user:***@host``; a user part
    alone in an HTTP(S) URL is usually a token too (``https://ghp_x@github.com``) →
    ``https://***@github.com``. SSH users (``ssh://git@host``) stay."""

    def one(m: re.Match[str]) -> str:
        scheme, info = m.group("scheme"), m.group("info")
        user, sep, _secret = info.partition(":")
        if sep:
            info = f"{user}:***"
        elif scheme.lower().startswith(("http", "git+http")):
            info = "***"
        return f"{scheme}{info}@"

    return _USERINFO_RE.sub(one, text)


def _clean_path(path: str) -> str:
    p = path.strip().strip("/")
    p = p.removesuffix(".git").rstrip("/")
    return p


def parse_remote_url(url: str) -> RemoteUrl | None:
    """``RemoteUrl`` for a remote of a host; None for local paths and unparsable values."""
    u = url.strip()
    if not u or u.startswith(("\\\\", "/", "file:")):
        return None
    if re.match(r"^[A-Za-z]:[\\/]", u):  # a Windows drive path
        return None
    if "://" in u:
        try:
            parts = urlsplit(u)
            port = parts.port
        except ValueError:
            return None
        scheme = parts.scheme.lower()
        if scheme.startswith("git+"):
            scheme = scheme[4:]
        if scheme.endswith("+ssh") or scheme == "ssh":
            scheme = "ssh"
        if scheme not in ("https", "http", "ssh", "git"):
            return None
        host = (parts.hostname or "").lower()
        path = _clean_path(parts.path)
        if not host or "/" not in path:
            return None
        return RemoteUrl(host, path, scheme, port)
    m = _SCP_RE.match(u)
    if m is None:
        return None
    host = m.group("host").lower()
    if len(host) == 1:  # "C:repo" — a drive, not a host
        return None
    path = _clean_path(m.group("path"))
    if "/" not in path:
        return None
    return RemoteUrl(host, path, "ssh")


def normalize_host(entry: str) -> str:
    """A settings entry (``"git.example.com"``, ``"https://git.example.com:8443/"``) as
    ``host`` or ``host:port`` (lower case)."""
    e = entry.strip()
    if not e:
        return ""
    if "://" not in e:
        e = "https://" + e
    try:
        parts = urlsplit(e)
        port = parts.port
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    if not host:
        return ""
    if port and port not in (80, 443):
        return f"{host}:{port}"
    return host


def provider_for_host(
    host: str,
    *,
    github_hosts: Iterable[str] = (),
    gitlab_hosts: Iterable[str] = (),
    guess: bool = True,
) -> ProviderKind | None:
    """The provider of ``host`` (``host`` or ``host:port``)."""
    h = host.lower()
    bare = h.split(":", 1)[0]
    bare = _HOST_ALIASES.get(bare, bare)
    gh = {normalize_host(x) for x in github_hosts} - {""}
    gl = {normalize_host(x) for x in gitlab_hosts} - {""}
    gh_bare = {x.split(":", 1)[0] for x in gh}
    gl_bare = {x.split(":", 1)[0] for x in gl}
    if bare == "github.com" or h in gh or bare in gh_bare:
        return "github"
    if bare == "gitlab.com" or h in gl or bare in gl_bare:
        return "gitlab"
    if guess:
        first = bare.split(".", 1)[0]
        if first == "github" and bare.count(".") >= 2:
            return "github"
        if first == "gitlab" and bare.count(".") >= 1:
            return "gitlab"
    return None


def remote_order(names: Sequence[str], preferred: str | None) -> list[str]:
    """``preferred`` (the current branch's remote) first, then ``origin``, then the rest in
    their order."""
    out: list[str] = []
    for n in (preferred, "origin", *names):
        if n and n in names and n not in out:
            out.append(n)
    return out


def detect_repo(
    remotes: Iterable[tuple[str, str]],
    *,
    preferred: str | None = None,
    github_hosts: Iterable[str] = (),
    gitlab_hosts: Iterable[str] = (),
    guess: bool = True,
) -> RepoRef | None:
    """The repository to use for code review: the first remote (``preferred``, ``origin``,
    others) whose URL is on a known host. ``remotes`` = ``(name, url)`` pairs."""
    by_name: dict[str, str] = {}
    for name, url in remotes:
        by_name.setdefault(name, url)
    ghs, gls = tuple(github_hosts), tuple(gitlab_hosts)
    for name in remote_order(list(by_name), preferred):
        url = by_name[name]
        parsed = parse_remote_url(url)
        if parsed is None:
            continue
        kind = provider_for_host(
            parsed.web_host, github_hosts=ghs, gitlab_hosts=gls, guess=guess
        ) or provider_for_host(parsed.host, github_hosts=ghs, gitlab_hosts=gls, guess=guess)
        if kind is None:
            continue
        if kind == "github" and parsed.path.count("/") != 1:
            continue
        host = _HOST_ALIASES.get(parsed.host, parsed.host)
        if parsed.scheme in ("https", "http") and host == parsed.host:
            host = parsed.web_host
        return RepoRef(kind, host, parsed.path, name, redact_url(url))
    return None

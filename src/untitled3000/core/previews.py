"""Preview providers (Plugin API 1.2.0): the pure rules of a tab's preview.

A *preview provider* shows something next to or below the editor of the tabs it applies to:
the built-in Markdown preview, or a plugin's page (``ctx.preview_provider``). The editor
implements the layouts once (``ui/editor/previews.py``); this module holds what does not
need a window:

* :class:`PreviewState` — what a tab remembers about its preview (kept in the session,
  ``ViewState.preview``): the chosen ``provider``, the ``layout`` (``"tabs"``: the editor
  *or* the preview, switched by the bar at the bottom; ``"split"``: both, side by side or
  one above the other; ``None``: the provider's default), which one is ``shown`` in the
  tabs layout, the ``sash`` (the editor's share of a split, 0..1; ``None``: the default),
  whether an ``always`` preview is ``collapsed``, and the page's own ``state``
  (``u3k.setState``).
* The transitions of the generic commands: :func:`toggle_preview` (``view.toggle_preview``),
  :func:`toggle_layout` (``view.toggle_preview_layout``), :func:`toggle_panel`
  (``view.toggle_preview_panel``), and :func:`parts` — which of editor / preview are
  visible. A provider's ``mode``: ``"toggle"`` (the Markdown way: Edit | Preview tabs or
  side by side) or ``"always"`` (split from the start; the preview collapses / expands).
* :func:`state_to_json` / :func:`parse_state` — the session field, validated (anything
  malformed falls back to the defaults, never fails a session).
* :func:`sash_ratio` / :func:`sash_position` — the split's position kept as a share, so it
  survives other window sizes.
* :func:`choose_provider` / :func:`order_providers` — several providers for one tab: the
  remembered one while it still applies, else the first by plugin name (built-in providers,
  plugin ``""``, first), then registration order.
* :func:`valid_provider_id`, :func:`check_debounce`, :func:`check_placement`,
  :func:`check_mode` — argument checks of ``ctx.preview_provider`` / ``ctx.tab_toolbar``.

Plugin API 1.3.0 added:

* :func:`hide` (a plugin's ``PreviewProvider.hide``) and :func:`layout_info` — what a
  plugin reads about a tab's preview (``PreviewProvider.state``,
  ``PreviewSession.layout_changed``); :func:`check_layout`.
* **Content conditions** — a provider may also ask for something in the text
  (``content=`` a regular expression searched in the first :data:`CONTENT_SCAN_BYTES` of
  the text, :func:`check_content`, :func:`head_text`, :func:`content_matches`); the editor
  checks again :data:`CONTENT_DELAY_MS` after the last edit and after saves.
* **Preview-only tabs** — files a provider opens as a preview only (no text in the
  editor); :func:`valid_provider_key` checks the key a tab remembers
  (``ViewState.preview_only``), :func:`only_parts` is what such a tab shows.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

type Layout = Literal["tabs", "split"]
type Shown = Literal["edit", "preview"]
type Mode = Literal["toggle", "always"]
type Placement = Literal["side", "bottom"]

LAYOUTS: tuple[Layout, ...] = ("tabs", "split")
SHOWN: tuple[Shown, ...] = ("edit", "preview")
MODES: tuple[Mode, ...] = ("toggle", "always")
PLACEMENTS: tuple[Placement, ...] = ("side", "bottom")

SASH_MIN = 0.05  # the editor's share of a split: never (almost) all or nothing
SASH_MAX = 0.95
DEFAULT_DEBOUNCE_MS = 300
MAX_DEBOUNCE_MS = 10_000
CARET_THROTTLE_MS = 100  # caret_moved at most this often (the newest position)
MAX_STATE_BYTES = 512 * 1024  # = api.MAX_STATE_BYTES
MAX_PROVIDER_KEY = 200
CONTENT_SCAN_BYTES = 64 * 1024  # a content condition looks at the start of the text only
CONTENT_DELAY_MS = 500  # content conditions are checked again this long after the last edit
MAX_CONTENT_PATTERN = 1000  # characters of a content regular expression
_ID = re.compile(r"[a-z0-9_]{1,64}")
_KEY = re.compile(r"[a-z0-9_][a-z0-9_.-]*")


# -- state ---------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class PreviewState:
    """What one tab remembers about its preview (module doc)."""

    provider: str | None = None
    layout: Layout | None = None
    shown: Shown = "edit"
    sash: float | None = None
    collapsed: bool = False
    state: Any = None


def effective_layout(state: PreviewState, mode: Mode, default: Layout = "tabs") -> Layout:
    """The layout in effect: ``always`` providers are always split; otherwise the tab's
    own choice, else ``default`` (the provider's — Markdown: ``markdown.preview.layout``)."""
    if mode == "always":
        return "split"
    return state.layout or default


def parts(state: PreviewState, mode: Mode, default: Layout = "tabs") -> tuple[bool, bool]:
    """``(editor visible, preview visible)``."""
    if mode == "always":
        return True, not state.collapsed
    if effective_layout(state, mode, default) == "split":
        return True, True
    return state.shown == "edit", state.shown == "preview"


def show(
    state: PreviewState, shown: Shown, *, layout: Layout | None = None, mode: Mode = "toggle"
) -> PreviewState:
    """Show the editor or the preview (an explicit choice, e.g. a link opened "on
    Preview"); ``layout`` also picks the layout. An ``always`` preview is expanded when the
    preview is asked for."""
    if mode == "always":
        return replace(state, collapsed=False) if shown == "preview" else state
    return replace(state, shown=shown, layout=layout if layout is not None else state.layout)


def toggle_preview(state: PreviewState, mode: Mode, default: Layout = "tabs") -> PreviewState:
    """``view.toggle_preview`` (Ctrl+K, Ctrl+V): tabs layout → Edit ⇄ Preview; split → back
    to the editor alone (tabs layout, Edit); ``always`` → collapse ⇄ expand."""
    if mode == "always":
        return replace(state, collapsed=not state.collapsed)
    if effective_layout(state, mode, default) == "split":
        return replace(state, layout="tabs", shown="edit")
    return replace(state, shown="preview" if state.shown == "edit" else "edit")


def toggle_layout(state: PreviewState, mode: Mode, default: Layout = "tabs") -> PreviewState | None:
    """``view.toggle_preview_layout``: split → tabs (Edit); tabs → split (the tab shown is
    kept for later). None for ``always`` providers (they are always split)."""
    if mode == "always":
        return None
    if effective_layout(state, mode, default) == "split":
        return replace(state, layout="tabs", shown="edit")
    return replace(state, layout="split")


def toggle_panel(state: PreviewState, mode: Mode, default: Layout = "tabs") -> PreviewState:
    """``view.toggle_preview_panel``: ``always`` → collapse ⇄ expand; ``toggle`` → as
    :func:`toggle_preview` (show / hide the preview)."""
    return toggle_preview(state, mode, default)


def hide(state: PreviewState, mode: Mode, default: Layout = "tabs") -> PreviewState:
    """Back to the editor alone (a plugin's ``PreviewProvider.hide``): ``always`` →
    collapsed; a split → the tabs layout on *Edit*; the tabs layout → *Edit*. A state that
    shows the editor alone already is returned unchanged."""
    if mode == "always":
        return state if state.collapsed else replace(state, collapsed=True)
    if effective_layout(state, mode, default) == "split":
        return replace(state, layout="tabs", shown="edit")
    return state if state.shown == "edit" else replace(state, shown="edit")


def only_parts() -> tuple[bool, bool]:
    """``(editor visible, preview visible)`` of a preview-only tab: the preview alone,
    whatever its state says (the state is kept for the page's own ``state``)."""
    return False, True


def layout_info(
    state: PreviewState, mode: Mode, default: Layout = "tabs", *, only: bool = False
) -> dict[str, Any]:
    """What a plugin reads about a tab's preview (``api.PreviewLayoutState``): the
    ``layout`` in effect, which side is ``shown`` in the tabs layout, whether an ``always``
    preview is ``collapsed``, whether the editor / the preview are visible (as the tab
    shows them when it is selected) and whether it is a preview-only tab."""
    editor, preview = only_parts() if only else parts(state, mode, default)
    return {
        "mode": mode,
        "layout": effective_layout(state, mode, default),
        "shown": state.shown,
        "collapsed": state.collapsed,
        "editor_visible": editor,
        "preview_visible": preview,
        "preview_only": only,
    }


# -- the session field ---------------------------------------------------------------------------
def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def clamp_sash(value: Any) -> float | None:
    """A sash share from a session or a drag: a finite number, clamped to
    ``[SASH_MIN, SASH_MAX]`` and rounded to 4 places; None for anything else."""
    f = _finite(value)
    if f is None:
        return None
    return round(min(SASH_MAX, max(SASH_MIN, f)), 4)


def _json_size(value: Any) -> int | None:
    try:
        text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except TypeError, ValueError, RecursionError:
        return None
    return len(text.encode("utf-8"))


def state_to_json(state: PreviewState) -> dict[str, Any] | None:
    """The session field of a tab (``ViewState.preview``); None when there is nothing to
    remember (all defaults)."""
    if state == PreviewState():
        return None
    out: dict[str, Any] = {
        "provider": state.provider,
        "layout": state.layout,
        "shown": state.shown,
        "sash": state.sash,
        "collapsed": state.collapsed,
    }
    if state.state is not None:
        out["state"] = state.state
    return out


def parse_state(raw: Any) -> PreviewState | None:
    """A tab's preview state from a session: each field validated on its own (a bad one
    takes its default); None when ``raw`` is not an object or everything is default."""
    if not isinstance(raw, dict):
        return None
    provider = raw.get("provider")
    if not valid_provider_key(provider):
        provider = None
    layout = raw.get("layout")
    shown = raw.get("shown")
    page_state = raw.get("state")
    size = _json_size(page_state) if page_state is not None else 0
    state = PreviewState(
        provider=provider,
        layout=layout if layout in LAYOUTS else None,
        shown=shown if shown in SHOWN else "edit",
        sash=clamp_sash(raw.get("sash")),
        collapsed=raw.get("collapsed") is True,
        state=page_state if size is not None and size <= MAX_STATE_BYTES else None,
    )
    return None if state == PreviewState() else state


# -- the split -----------------------------------------------------------------------------------
def sash_ratio(position: int, total: int) -> float | None:
    """The editor's share of a split from the sash ``position`` (pixels from the left /
    top) in a splitter ``total`` pixels wide / high; None when the size is unknown."""
    if total <= 0:
        return None
    return clamp_sash(position / total)


def sash_position(
    ratio: float | None, total: int, *, default: float = 0.5, minimum: int = 0
) -> int:
    """The sash position for a share (``default`` when None), at least ``minimum`` pixels
    from either edge when the splitter is big enough."""
    share = clamp_sash(ratio if ratio is not None else default) or 0.5
    pos = round(total * share)
    if total >= 2 * minimum:
        pos = min(max(pos, minimum), total - minimum)
    return max(0, pos)


# -- choosing among providers --------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Candidate:
    """A provider that applies to a tab: its ``key`` (``markdown``, ``<plugin>.<id>``), its
    plugin (``""`` for built-in providers) and its registration order."""

    key: str
    plugin: str = ""
    seq: int = 0


def order_providers(candidates: Sequence[Candidate]) -> list[str]:
    """The keys by plugin name (built-in first), then registration order."""
    return [c.key for c in sorted(candidates, key=lambda c: (c.plugin, c.seq, c.key))]


def choose_provider(candidates: Sequence[Candidate], remembered: str | None) -> str | None:
    """The provider of a tab: the remembered one while it applies, else the first of
    :func:`order_providers`; None when none applies."""
    keys = order_providers(candidates)
    if not keys:
        return None
    if remembered is not None and remembered in keys:
        return remembered
    return keys[0]


# -- arguments -----------------------------------------------------------------------------------
def valid_provider_id(value: Any) -> bool:
    """A provider or tab toolbar id: 1-64 lower case letters, digits and ``_``."""
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def check_debounce(value: Any) -> int:
    """``debounce_ms``: whole milliseconds, 0..10000 (``TypeError`` / ``ValueError``)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("debounce_ms must be an int (milliseconds)")
    if not 0 <= value <= MAX_DEBOUNCE_MS:
        raise ValueError(f"debounce_ms must be between 0 and {MAX_DEBOUNCE_MS}")
    return value


def check_placement(value: Any) -> Placement:
    if value not in PLACEMENTS:
        raise ValueError(f'placement must be "side" or "bottom", not {value!r}')
    return value


def check_mode(value: Any) -> Mode:
    if value not in MODES:
        raise ValueError(f'mode must be "toggle" or "always", not {value!r}')
    return value


def check_layout(value: Any) -> Layout | None:
    """``PreviewProvider.show(view, layout=…)``: None (keep), ``"tabs"`` or ``"split"``."""
    if value is None:
        return None
    if value not in LAYOUTS:
        raise ValueError(f'layout must be "tabs", "split" or None, not {value!r}')
    return value


def valid_provider_key(value: Any) -> bool:
    """A provider key a session may name: ``markdown`` or ``<plugin>.<provider id>``."""
    return (
        isinstance(value, str)
        and len(value) <= MAX_PROVIDER_KEY
        and _KEY.fullmatch(value) is not None
    )


# -- content conditions --------------------------------------------------------------------------
def check_content(value: Any) -> re.Pattern[str] | None:
    """``content=``: None, or a regular expression (``str``, at most
    :data:`MAX_CONTENT_PATTERN` characters; compiled with ``re.MULTILINE``, so ``^`` / ``$``
    match at every line). ``TypeError`` / ``ValueError`` (not a valid expression)."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"content must be a regular expression (str), not {type(value).__name__}")
    if not value or len(value) > MAX_CONTENT_PATTERN:
        raise ValueError(f"content must be 1..{MAX_CONTENT_PATTERN} characters")
    try:
        return re.compile(value, re.MULTILINE)
    except re.error as e:
        raise ValueError(f"content is not a valid regular expression: {e}") from None


def head_text(data: bytes, limit: int = CONTENT_SCAN_BYTES) -> str:
    """The first ``limit`` bytes of UTF-8 text as a string; a character cut at the end (or
    a byte that is not UTF-8) is dropped, never an error."""
    return data[:limit].decode("utf-8", errors="ignore")


def content_matches(pattern: re.Pattern[str] | None, head: str) -> bool:
    """A content condition on the start of the text (None: no condition — it holds)."""
    return pattern is None or pattern.search(head) is not None

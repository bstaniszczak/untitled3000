"""Single instance at startup: own the instance, or hand the command line to the editor that
does (docs/dev/sessions.md, "Single instance").

:func:`start` runs first in ``__main__.main`` — before ``wx`` is imported, so a hand-over
costs a few milliseconds and never opens a window. Outcomes (:class:`Start`):

* ``owner`` — this process owns the instance: it uses the session (hot exit) and answers
  later starts through ``server`` (``ui/instance_requests.py`` serves it once the window is
  up). Also when no endpoint can be made at all (logged): sessions are still safe against a
  second process (``core/session.py``), only the hand-over is missing.
* ``handed_over`` — the running editor took the command line: exit 0.
* ``separate`` — run *without* the session (never read, written or deleted; no hot exit):
  ``--new-instance``, or the owner did not answer in time (hung / dying), refused the
  request, or a benchmark / self-test run found another editor on its data folder.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from untitled3000 import platform
from untitled3000.core.instance import (
    CLOSING,
    CONNECT_TIMEOUT_S,
    MAX_MESSAGE_BYTES,
    REPLY_TIMEOUT_S,
    ProtocolError,
    Request,
    decode_reply,
    encode_request,
    instance_id,
)

log = logging.getLogger(__name__)

type StartKind = Literal["owner", "handed_over", "separate"]


@dataclass(frozen=True, slots=True)
class Start:
    kind: StartKind
    server: platform.InstanceServer | None = None
    reason: str = ""


def start(
    data_dir: Path,
    args: list[str],
    *,
    new_instance: bool = False,
    hand_over: bool = True,
    cwd: str | None = None,
    runtime_dir: Path | None = None,
    connect_timeout: float = CONNECT_TIMEOUT_S,
    reply_timeout: float = REPLY_TIMEOUT_S,
) -> Start:
    """Own the instance of ``data_dir`` or hand ``args`` (absolute paths) to its owner.

    ``hand_over=False`` (benchmarks, self-test): never send; run separately when another
    editor owns the instance. Never raises."""
    if new_instance:
        return Start("separate", reason="--new-instance")
    iid = instance_id(data_dir)
    give_up = time.monotonic() + connect_timeout + reply_timeout
    # the owner may exit between our claim and our request, or be closing its window:
    # try again (to hand over to it, or to own the instance once it is gone)
    while time.monotonic() < give_up:
        try:
            server = platform.claim_instance(
                iid, max_bytes=MAX_MESSAGE_BYTES, runtime_dir=runtime_dir
            )
        except OSError as e:
            log.warning("single instance unavailable (%s): starting without it", e)
            return Start("owner", reason=f"no endpoint: {e}")
        if server is not None:
            return Start("owner", server)
        if not hand_over:
            return Start("separate", reason="another editor uses this data folder")
        request = Request(cwd or os.getcwd(), list(args), {})
        try:
            raw = platform.send_to_instance(
                iid,
                encode_request(request),
                max_bytes=MAX_MESSAGE_BYTES,
                connect_timeout=connect_timeout,
                reply_timeout=reply_timeout,
                runtime_dir=runtime_dir,
            )
        except platform.InstanceUnavailable:
            time.sleep(0.05)
            continue
        except (OSError, ProtocolError) as e:
            return Start("separate", reason=f"the running editor did not answer ({e})")
        try:
            reply = decode_reply(raw)
        except ProtocolError as e:
            return Start("separate", reason=f"the running editor answered nonsense ({e})")
        if reply.ok:
            return Start("handed_over")
        if reply.error == CLOSING:
            time.sleep(0.25)  # its window is closing: the process ends soon
            continue
        return Start("separate", reason=f"the running editor refused: {reply.error}")
    return Start("separate", reason="the running editor is still closing")

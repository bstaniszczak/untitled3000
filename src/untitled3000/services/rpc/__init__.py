"""Transport mechanics shared by the message-based clients (LSP, DAP); wx-free, asyncio.

* :class:`~untitled3000.services.rpc.transport.StreamTransport` — the byte pipe to one peer:
  a spawned process (stdin / stdout, stderr drained into the log with a short tail kept) or
  an already connected stream pair (a TCP socket); the read loop feeding a sans-IO
  connection, the write path, end of stream, kill + close.
* :class:`~untitled3000.services.rpc.pending.PendingRequests` — our requests waiting for an
  answer: futures by id, timeouts, give-up on cancel / timeout, failing them all at the end.

The protocols (JSON-RPC 2.0 for LSP, DAP's ``seq`` envelope), their handshakes, events and
server / reverse requests stay in each client, which owns one transport and one pending map
(composition). Docs: ``docs/dev/lsp.md`` / ``docs/dev/debugger.md``.
"""

from untitled3000.services.rpc.pending import PendingRequests
from untitled3000.services.rpc.transport import Codec, StreamTransport

__all__ = ["Codec", "PendingRequests", "StreamTransport"]

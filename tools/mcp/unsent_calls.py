"""A ``tools/call`` whose connection was never made: the mark it gets, and the wait for its server to come back.

Separate from ``errors`` and ``runtime``: a process that outlives ``hermes update`` keeps those in memory and
loads ``handlers`` from the new files, so a name added to them would fail its next MCP call.
"""

import time
from typing import Any

from tools.context import is_interrupted

# Value recorded among a call's HTTP statuses (``errors._TOOL_CALL_STATUSES``): no server can have acted on it.
RPC_NOT_SENT = 0
RESTART_WAIT_SECONDS = 15.0
_POLL_SECONDS = 0.05
# The reconnect task may sleep through the end of the wait: it tries once more this long before it.
_LAST_TRY_SECONDS = 3.0


def never_sent(statuses: dict) -> bool:
    """True when every request this call made met a closed door. One that got through means the tool may have run."""
    return bool(statuses) and set(statuses.values()) == {RPC_NOT_SENT}


def wait_for_restart(server: Any, failed_session: Any, deadline: float) -> bool:
    """Reconnect *server* and wait until *deadline* (``time.monotonic()``) for a session other than the one that
    was refused; another call may have rebuilt it already. Raises ``InterruptedError`` as soon as the user stops."""
    from tools.mcp import runtime as _loop  # health: allow PLC0415 -- runtime imports errors, which imports this

    def ready() -> bool:
        session = getattr(server, "session", None)
        return session is not None and session is not failed_session and _loop._server_is_ready(server)

    def reconnect() -> None:
        if not ready() and getattr(server, "_in_connect_attempt", False) is not True:
            server._ready.clear()
            server._reconnect_event.set()

    def last_try() -> None:
        if not ready() and _loop._can_proactively_wake(server):
            server._reconnect_retries = 0  # an extra attempt must not park a slow server, and drop its tools, sooner
            server._reconnect_event.set()

    loop = _loop._store.loop
    if loop is None or not loop.is_running():
        return False
    loop.call_soon_threadsafe(reconnect)
    tried_last = deadline - time.monotonic() <= _LAST_TRY_SECONDS
    while True:
        if is_interrupted():
            raise InterruptedError("User sent a new message")
        now = time.monotonic()
        if now >= deadline or server._shutdown_event.is_set():
            return False
        if ready():
            return True
        if not tried_last and deadline - now <= _LAST_TRY_SECONDS:
            tried_last = True
            loop.call_soon_threadsafe(last_try)
        time.sleep(min(_POLL_SECONDS, deadline - now))

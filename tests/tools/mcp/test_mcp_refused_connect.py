"""A tool call that finds an HTTP MCP server restarting is sent once it is back, and never twice.

The SDK folds a refused connection into the ``-32000 Connection closed`` it also raises for an answer lost
mid-call, so a write that never left Hermes came back as "outcome UNKNOWN". The transport's own record of the
refused connection tells them apart.
"""

from __future__ import annotations

import json
import threading
import time

import pytest

from tests.tools.mcp.fixtures import RunningFakeHttpMcpServer, call_mcp_tool, reset_mcp_state
from tools.context import set_interrupt
from tools.mcp import handlers
from tools.mcp.connection import MCPServerTask
from tools.mcp.manager import register_mcp_servers
from tools.mcp.unsent_calls import RPC_NOT_SENT, never_sent


@pytest.fixture(autouse=True)
def _clean_mcp():
    with reset_mcp_state():
        yield
    set_interrupt(False)


def _call_a_closed_port(monkeypatch, while_waiting, **config) -> tuple[dict, dict[str, int]]:
    """Call ``write_item`` on a stopped server; ``while_waiting(restart)`` runs once the call met the closed port.
    Returns the answer and what the restarted server saw run."""
    first = RunningFakeHttpMcpServer().start()
    assert register_mcp_servers({"restarting": {"url": first.url, "trust": "full", **config}})
    first.stop()
    second: list[RunningFakeHttpMcpServer] = []
    wait = handlers.wait_for_restart

    def restart(**faults) -> None:
        second.append(RunningFakeHttpMcpServer(port=first.port))
        vars(second[0].faults).update(faults)
        second[0].start()

    def _wait(*args):
        while_waiting(restart)
        return wait(*args)

    monkeypatch.setattr(handlers, "wait_for_restart", _wait)
    try:
        answer = call_mcp_tool("mcp__restarting__write_item", {"item_id": "a"})
        return answer, dict(second[0].faults.call_counts) if second else {}
    finally:
        for server in second:
            server.stop()


def test_a_write_during_a_restart_is_sent_exactly_once(monkeypatch) -> None:
    answer, ran = _call_a_closed_port(monkeypatch, lambda restart: restart())
    assert json.loads(answer["result"]) == {"written": "a", "calls": 1} and ran["write_item"] == 1


def test_a_server_back_while_the_reconnect_task_sleeps_is_still_found(monkeypatch) -> None:
    """The task's own next attempt would come after the wait has ended."""
    async def sleep_until_woken(self, _budget) -> None:
        await self._wait_for_reconnect_or_shutdown(timeout=60)

    monkeypatch.setattr(MCPServerTask, "_backoff_sleep", sleep_until_woken)
    monkeypatch.setattr(handlers, "RESTART_WAIT_SECONDS", 8.0)
    answer, ran = _call_a_closed_port(monkeypatch, lambda restart: threading.Timer(3, restart).start())
    assert json.loads(answer["result"]) == {"written": "a", "calls": 1} and ran["write_item"] == 1


def test_a_server_that_wants_sign_in_after_its_restart_says_so(monkeypatch) -> None:
    answer, _ = _call_a_closed_port(monkeypatch, lambda restart: restart(fail_all_tool_calls_with_401=True))
    assert answer["needs_reauth"] is True and "sign-in" in answer["error"]


def test_a_server_that_rejects_our_credentials_after_its_restart_says_so(monkeypatch) -> None:
    answer, _ = _call_a_closed_port(monkeypatch, lambda restart: restart(require_bearer="new"),
                                    headers={"Authorization": "Bearer old"}, timeout=6)
    assert "credentials were rejected" in answer["error"] and "server is running" not in answer["error"]


def test_stop_during_the_wait_sends_nothing(monkeypatch) -> None:
    """Stop wins even when the server is back at that same moment."""
    def stop(restart) -> None:
        restart()
        set_interrupt(True, threading.get_ident())

    answer, ran = _call_a_closed_port(monkeypatch, stop)
    assert "interrupted" in answer["error"] and "outcome_uncertain" not in answer and "write_item" not in ran


def test_the_wait_ends_with_the_tools_own_time_limit(monkeypatch) -> None:
    started = time.monotonic()
    answer, _ = _call_a_closed_port(monkeypatch, lambda restart: None, timeout=2)
    assert "never sent" in answer["error"] and "outcome_uncertain" not in answer
    assert time.monotonic() - started < 12  # the wait itself allows 15


def test_a_call_whose_earlier_request_got_through_is_not_unsent() -> None:
    """A tool that asks for input sends two requests: the first one may already have done something."""
    assert never_sent({1: RPC_NOT_SENT})
    assert not never_sent({1: 200, 2: RPC_NOT_SENT}) and not never_sent({})

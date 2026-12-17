# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`vam-mcp call` (G-032): a script calls a hub tool through the same gates an agent meets.

Design: docs/superpowers/specs/2026-11-27-call-cli-design.md. The command is an MCP CLIENT of
`python -m vam_mcp`, the proxy every client app runs, so the call goes down the hub's own path:
permission classes, the audio routing, path guards, `untrusted_text` and the lease are the hub's,
not a copy of them. `plugin call` uses the same connection (`hub_session`).

Two things are refused here, before any hub contact:

* a CLIENT-GATED tool (`router.CLIENT_GATED_TOOLS`): it exists so the user's MCP client asks a
  person by name (D-048), and this command asks nobody. A guard rail on this surface, not a
  security boundary -- any local process can run the stdio proxy itself (D-032's same honesty).
* a one-shot `<op>_commit`: a commit token belongs to the hub CONNECTION that previewed (D-010),
  and every one-shot call is a new connection, so it could only ever fail. `--stream` runs the
  preview and the commit on one connection.

Arguments are never echoed (a commit token rides in them); the hub's attach token is the proxy's
business and never reaches this module.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import queue
import sys
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Protocol

from vam_mcp.bundle import command_line, self_command

#: Exit codes, shared with `plugin call`: a result, a refusal or error, bad arguments, no hub.
EXIT_OK, EXIT_FAILED, EXIT_BAD_ARGUMENTS, EXIT_UNREACHABLE = 0, 1, 2, 3

_COMMIT_SUFFIX = "_commit"


def _human_route(name: str) -> str:
    """Where a person can do a client-gated thing without an agent, when such a command exists,
    spelled for this install (the release bundle has no `vam-mcp` command; review of #310, I2)."""
    if name == "vam_lease_human":
        return f"; or run `{command_line('lease', 'human', 'on')}` (and `off`) yourself"
    if name == "vam_trust_plugin":
        return (
            f"; or approve it yourself: `{command_line('trust', 'pending')}`, then "
            f"`{command_line('trust', 'opt-in')}`"
        )
    if name == "vam_mcp_update":
        return (
            f"; or run `{command_line('update')}` (it checks) and "
            f"`{command_line('update', '--apply')}` (or `--rollback`) yourself"
        )
    if name == "vam_adapter_vpb_tag_delete":
        # D-080: VPB's own Tag Editor deletes and merges tags and categories too.
        return (
            "; or do it yourself in VPB's Tag Editor (its delete and merge, or Category, then "
            "Manage categories)"
        )
    return ""


class ToolCaller(Protocol):
    """What a hub connection offers this command: the MCP client's `call_tool`."""

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any: ...


@contextlib.asynccontextmanager
async def hub_session(env: dict[str, str]) -> AsyncIterator[ToolCaller]:
    """One MCP client connection to the shared hub. `python -m vam_mcp` attaches to the running
    hub (or starts one), exactly as a client app's configured server does. It gets the caller's
    WHOLE environment (review of Task 11, I-6): the MCP client's default keeps only a few
    variables, and a hub started without VAM_MCP_* would miss its state directory, token and VaM
    root -- and the lease session (`VAM_LEASE_SESSION`) would not reach the proxy."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    command = self_command()  # through boot.py in a release bundle (update-channel spec 5.1)
    params = StdioServerParameters(command=command[0], args=command[1:], env=proxy_env(env))
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        yield session


def proxy_env(env: dict[str, str]) -> dict[str, str]:
    """The environment of this command's proxy: ``env`` and the one-shot marker (D-096, G6). The
    command attaches as its Claude session, which may hold the VaM lease by another route (a
    script, a vamctl), so its proxy tells the hub it is one-shot: its detach then ends only a
    lease it took itself."""
    from vam_mcp.shared_hub import ENV_ONE_SHOT

    return {**env, ENV_ONE_SHOT: "1"}


def leaf_messages(exc: BaseException) -> list[str]:
    """The innermost messages of an exception (group): what actually went wrong."""
    if isinstance(exc, BaseExceptionGroup):
        return [m for sub in exc.exceptions for m in leaf_messages(sub)]
    return [f"{type(exc).__name__}: {exc}"]


def gated_refusal(name: str) -> dict[str, Any] | None:
    """The refusal for a client-gated tool, shaped like the hub's own error structure; None for
    any other name. The set is the router's, imported, so the two cannot drift."""
    from vam_mcp.router import CLIENT_GATED_TOOLS

    if name not in CLIENT_GATED_TOOLS:
        return None
    message = (
        f"{name} is published so your MCP client asks a person before it runs (D-048), and "
        f"`{command_line('call')}` asks nobody, so it does not call it. To do this, ask your "
        f"agent: your MCP client then asks you{_human_route(name)}."
    )
    return {"category": "permission_denied", "retriable": False, "message": message}


def one_shot_commit(name: str) -> bool:
    """Is `name` the commit half of a two-call op (`<op>_commit`, op in IRREVERSIBLE_OPS)?"""
    from vam_mcp.core_tools import IRREVERSIBLE_OPS

    return name.endswith(_COMMIT_SUFFIX) and name[: -len(_COMMIT_SUFFIX)] in IRREVERSIBLE_OPS


def _text(result: Any) -> str:
    return " ".join(getattr(c, "text", "") for c in getattr(result, "content", None) or []).strip()


def _result_value(result: Any) -> Any:
    """A successful result as JSON: the hub's structured content, else its text."""
    structured = getattr(result, "structured_content", None)
    return structured if structured is not None else _text(result)


def _error_value(result: Any) -> dict[str, Any]:
    """A failed result as the hub's error structure ({category, retriable, message[, details]})."""
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict) and "category" in structured:
        return structured
    return {"category": None, "retriable": False, "message": _text(result)}


def _emit(value: Any) -> None:
    print(json.dumps(value), flush=True)


def _unreachable(exc: BaseException) -> int:
    detail = "; ".join(leaf_messages(exc))
    print(f"call: could not reach the VaM MCP hub: {detail}", file=sys.stderr)
    return EXIT_UNREACHABLE


def _parse_arguments(raw: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


#: Ctrl+C: the shell's convention (128 + SIGINT), as the proxy itself exits.
EXIT_INTERRUPTED = 130


def run_call(
    tool: str | None, raw_arguments: str, *, stream: bool, env: dict[str, str] | None = None
) -> int:
    """`vam-mcp call <tool> ['<json>']` or `vam-mcp call --stream`; returns the exit code."""
    child_env = dict(os.environ if env is None else env)
    if stream == bool(tool):
        print(
            f"call: name ONE tool (`{command_line('call', '<tool>', repr('<json>'))}`), or pass "
            "--stream alone to read JSON request lines from stdin",
            file=sys.stderr,
        )
        return EXIT_BAD_ARGUMENTS
    try:
        if stream or tool is None:  # (tool is None only with --stream, checked above)
            return asyncio.run(_with_hub(child_env, _stream))
        return _one_shot(tool, raw_arguments, child_env)
    except KeyboardInterrupt:
        print("call: interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED


def _one_shot(tool: str, raw_arguments: str, env: dict[str, str]) -> int:
    arguments = _parse_arguments(raw_arguments)
    if arguments is None:
        print(
            'call: the arguments must be a JSON object, e.g. \'{"atom": "Person"}\'',
            file=sys.stderr,
        )
        return EXIT_BAD_ARGUMENTS
    if one_shot_commit(tool):
        op = tool[: -len(_COMMIT_SUFFIX)]
        print(
            f"call: {tool} needs the commit token {op} issued, and a token belongs to the hub "
            "connection that previewed; each one-shot call is a new connection. Run the preview "
            f"and the commit as two lines of one `{command_line('call', '--stream')}`: {op} first, "
            f"then {tool} with the commit_token from its reply.",
            file=sys.stderr,
        )
        return EXIT_BAD_ARGUMENTS
    refusal = gated_refusal(tool)
    if refusal is not None:
        _emit(refusal)
        print(f"call: {tool} refused: {refusal['message']}", file=sys.stderr)
        return EXIT_FAILED

    async def body(call: _Call) -> int:
        ok, value = await call(tool, arguments)
        _emit(value)
        if ok:
            return EXIT_OK
        print(
            f"call: {tool} failed [{value.get('category')}]: {value.get('message')}",
            file=sys.stderr,
        )
        return EXIT_FAILED

    return asyncio.run(_with_hub(env, body))


# --- the hub connection, and what counts as losing it ---------------------------------------------

#: One call on the connection: (ok, the result) or (False, the hub's error structure).
_Call = Callable[[str, dict[str, Any]], Awaitable[tuple[bool, Any]]]


class _Lost(Exception):
    """The hub could not be reached, or the connection went away: nothing more can be answered."""

    def __init__(self, cause: BaseException) -> None:
        super().__init__(str(cause))
        self.cause = cause


def connection_lost(exc: BaseException) -> bool:
    """Is `exc` the connection going away (exit 3), rather than a failure AFTER the request was
    sent (the client's own output-schema check, a JSON-RPC error, a timeout)? Review of G-032
    (I2): the second kind may have been applied, so it must never read as "no hub"."""
    import anyio
    from mcp.shared.exceptions import MCPError
    from mcp_types import CONNECTION_CLOSED

    if isinstance(exc, BaseExceptionGroup):
        return any(connection_lost(sub) for sub in exc.exceptions)
    if isinstance(exc, MCPError):
        return exc.code == CONNECTION_CLOSED
    if isinstance(exc, TimeoutError):  # an OSError, but the request may still have been applied
        return False
    return isinstance(
        exc, OSError | anyio.ClosedResourceError | anyio.BrokenResourceError | anyio.EndOfStream
    )


def _client_failure(exc: BaseException) -> dict[str, Any]:
    detail = "; ".join(leaf_messages(exc))
    return {
        "category": "internal",
        "retriable": False,
        "message": (
            f"the request was sent, then the MCP client failed ({detail}); the call may have been "
            "applied: check its effect before retrying"
        ),
    }


def _lost_in(exc: BaseException) -> _Lost | None:
    if isinstance(exc, _Lost):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            found = _lost_in(sub)
            if found is not None:
                return found
    return None


async def _with_hub(env: dict[str, str], body: Callable[[_Call], Awaitable[int]]) -> int:
    """Run `body` with a call function on ONE hub connection, opened at its first call. A
    connection that cannot be opened or goes away exits 3. An error closing it AFTER the body
    finished is reported, and the answers already printed stand."""
    finished = False
    code = EXIT_OK
    try:
        async with contextlib.AsyncExitStack() as stack:
            session: ToolCaller | None = None

            async def call(tool: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
                nonlocal session
                if session is None:
                    try:
                        session = await stack.enter_async_context(hub_session(env))
                    except Exception as exc:  # exception groups, McpError, OSError...
                        raise _Lost(exc) from exc
                try:
                    result = await session.call_tool(tool, arguments)
                except Exception as exc:
                    if connection_lost(exc):
                        raise _Lost(exc) from exc
                    return False, _client_failure(exc)
                if getattr(result, "is_error", False):
                    return False, _error_value(result)
                return True, _result_value(result)

            code = await body(call)
            finished = True
    except Exception as exc:
        lost = _lost_in(exc)
        if lost is not None:
            return _unreachable(lost.cause)
        if not finished:
            return _unreachable(exc)
        detail = "; ".join(leaf_messages(exc))
        print(
            f"call: the hub connection did not close cleanly ({detail}); the answers above stand",
            file=sys.stderr,
        )
    return code


# --- --stream ------------------------------------------------------------------------------------


def _bad_line(tool: Any, message: str) -> dict[str, Any]:
    return {
        "tool": tool if isinstance(tool, str) else None,
        "ok": False,
        "error": {"category": "bad_request", "retriable": False, "message": message},
    }


def _request(raw: str | bytes) -> tuple[str, dict[str, Any]] | dict[str, Any] | None:
    """A stream line as (tool, arguments), the bad_request reply for it, or None (blank). Bytes
    are decoded as UTF-8 whatever the console code page (review of G-032, I1: a cp1252 pipe
    turned a non-ASCII atom name into mojibake and sent it)."""
    if isinstance(raw, bytes):
        try:
            line = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            return _bad_line(None, f"the line is not UTF-8 ({exc})")
    else:
        line = raw
    if not line.strip():
        return None
    try:
        doc = json.loads(line)
    except ValueError as exc:
        return _bad_line(None, f"the line is not JSON ({exc})")
    if not isinstance(doc, dict):
        return _bad_line(None, 'a line must be a JSON object: {"tool": ..., "arguments": {...}}')
    tool, arguments = doc.get("tool"), doc.get("arguments", {})
    if not isinstance(tool, str) or not tool:
        return _bad_line(tool, "the line needs a 'tool' string")
    if not isinstance(arguments, dict):
        return _bad_line(tool, "'arguments' must be a JSON object")
    return tool, arguments


def _stdin_source() -> Any:
    """What the reader thread reads: an UNBUFFERED binary handle on stdin's descriptor. A daemon
    thread blocked in a BufferedReader's readline holds that reader's lock, and the interpreter's
    shutdown then dies with "Fatal Python error: _enter_buffered_busy" (an access violation on
    Windows) instead of exiting -- found by the re-review on Ctrl+C with the pipe still open. A raw
    FileIO takes no such lock. A stand-in with no descriptor (a test double) is read as it is."""
    try:
        fd = sys.stdin.fileno()
    except (AttributeError, OSError, ValueError):  # None under pythonw; a test double
        return getattr(sys.stdin, "buffer", None) or sys.stdin
    return open(fd, "rb", buffering=0, closefd=False)  # noqa: SIM115 - lives as long as stdin


class _LineReader:
    """Reads stdin one line per ask, on a DAEMON thread: never ahead of the replies (a script may
    write its next line only after reading the last reply), and Ctrl+C is not held up by a thread
    blocked in readline (asyncio's own executor joins its threads at exit; the handle is raw, so
    the blocked thread holds no lock the shutdown needs)."""

    def __init__(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._asks: queue.SimpleQueue[asyncio.Future[str | bytes]] = queue.SimpleQueue()
        threading.Thread(target=self._run, name="vam-mcp-call-stdin", daemon=True).start()

    def _run(self) -> None:
        future = self._asks.get()
        try:
            source = _stdin_source()
        except Exception as exc:  # noqa: BLE001 - handed to the reader, raised there
            self._hand(future, exc)
            return
        while True:
            try:
                raw: str | bytes = source.readline()
            except Exception as exc:  # noqa: BLE001 - handed to the reader, raised there
                self._hand(future, exc)
                return
            self._hand(future, raw)
            if not raw:
                return
            future = self._asks.get()

    def _hand(self, future: asyncio.Future[str | bytes], value: str | bytes | Exception) -> None:
        def settle() -> None:
            if future.done():
                return
            if isinstance(value, Exception):
                future.set_exception(value)
            else:
                future.set_result(value)

        with contextlib.suppress(RuntimeError):  # the loop already closed: nobody is waiting
            self._loop.call_soon_threadsafe(settle)

    async def readline(self) -> str | bytes:
        future: asyncio.Future[str | bytes] = self._loop.create_future()
        self._asks.put(future)
        return await future


async def _stream(call: _Call) -> int:
    """One reply line per request line, on ONE hub connection. Exit: 3 once the connection is
    lost (raised to _with_hub); else 2 if a line was malformed, 1 if a call failed."""
    worst = EXIT_OK
    reader = _LineReader()
    while True:
        try:
            raw = await reader.readline()
        except Exception as exc:  # stdin itself: absent (pythonw) or broken -- not the hub
            print(f"call: cannot read stdin: {type(exc).__name__}: {exc}", file=sys.stderr)
            return EXIT_BAD_ARGUMENTS
        if not raw:
            break
        request = _request(raw)
        if request is None:
            continue
        if isinstance(request, dict):
            _emit(request)
            worst = max(worst, EXIT_BAD_ARGUMENTS)
            continue
        tool, arguments = request
        refusal = gated_refusal(tool)
        if refusal is not None:
            _emit({"tool": tool, "ok": False, "error": refusal})
            worst = max(worst, EXIT_FAILED)
            continue
        ok, value = await call(tool, arguments)
        if ok:
            _emit({"tool": tool, "ok": True, "result": value})
        else:
            _emit({"tool": tool, "ok": False, "error": value})
            worst = max(worst, EXIT_FAILED)
    return worst

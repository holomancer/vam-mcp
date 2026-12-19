# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The MCP server layer - wraps ProviderRegistry + VamTransport as a low-level MCP Server (D-016).

Uses the bundled ``mcp`` SDK's low-level ``Server`` (not high-level FastMCP): the ``list_tools()``
handler hand-builds the emitted ``types.Tool`` objects, so hub-internal fields
(``permission``/``requires_polling``) never reach client JSON. ``tools/list_changed`` reaches
every connected session through ``list_changed.py`` (P0-4; the SDK does not auto-broadcast
dynamic adds - D-014/D-016).

The concrete Streamable-HTTP wire wraps this ``Server`` (follow-up P1-02b: it needs the SDK's
``StreamableHTTPSessionManager`` lifecycle + an integration test). Tests drive it over a real
in-memory MCP client session.
"""

from __future__ import annotations

import base64
import json
import logging
import time
from collections.abc import Awaitable, Mapping
from typing import Any, TypeVar

import anyio
import jsonschema
import mcp.types as types
from mcp.server import ServerRequestContext
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.models import InitializationOptions
from mcp.shared.exceptions import MCPError

from vam_mcp.annotations import tool_annotations
from vam_mcp.core_tools import CORE_TOOLS, IRREVERSIBLE_OPS, CoreToolError, UnknownToolError
from vam_mcp.errors import D011Category, is_retriable
from vam_mcp.list_changed import ToolListAttachment
from vam_mcp.models import ProviderKind
from vam_mcp.output_types import coerce
from vam_mcp.plugin_schema import publishable_output_schema
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter, HubToolError, _scanned_error, is_read_call
from vam_mcp.tools import merges
from vam_mcp.transport import VamTransport
from vam_mcp.untrusted_text import attach, clean_prose

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: §16 discoverability resources -- a client reads these to learn the surface without a bulk dump.
CAPABILITIES_URI = "vam://hub/capabilities"
HEALTH_URI = "vam://hub/health"
USAGE_GUIDE_PROMPT = "vam_usage_guide"


def build_instructions(router: HubRouter) -> str:
    """The usage guide, sent as the server's `instructions` on initialize (P0-3, audit 01 I2).

    Generated, not hand-kept where the code can say it: the two-call list comes from the
    irreversible-op table, so it cannot drift (the hand-written guide had: it still said unmuting
    was blocked outright after D-038 made that a setting). The audio line is fixed text since
    D-048 gave audio output its own tool. Discovery and the two-call rule come first: Claude Code
    loads instructions at session start and caps them at 4,096 characters.
    `tests/test_instructions.py` pins every tool name it mentions to the published table.
    """
    two_call = ", ".join(sorted(IRREVERSIBLE_OPS))
    audio = (
        "AUDIO: playing sound is an ordinary control. Mute, unmute, volume and audio devices "
        "change ONLY through vam_core_audio_output, which the user's MCP client can gate on its "
        "own: it can ask them first, or deny or allow it."
    )
    return (
        "VaM MCP drives a running Virt-A-Mate (VaM).\n"
        "1. START with vam_health: is VaM connected (if not, the one cause and the fix; if VaM is "
        "simply closed, vam_process launches it; after a crash, read its logs first with "
        "vam_process mode logs), who "
        "holds the lease, fps. Discover with vam_list_capabilities / vam_list_tools{name} "
        "(one tool's live schema) instead of dumping everything; vam_find_content finds "
        "installed content.\n"
        "2. IRREVERSIBLE ops are TWO-CALL: <op> PREVIEWS (changes nothing, returns a "
        "commit_token); <op>_commit acts with that token. The token is single-use, lasts 15 "
        "minutes, and is refused if atoms were added, removed or renamed since. The commit "
        "names the target again; other options default to the preview's, except "
        "autoCheckpoint:false and merge:true, which it must state. "
        f"Two-call ops: {two_call}.\n"
        "3. LEASE: sessions share one VaM. A change takes vam_lease implicitly when free and is "
        "refused (lease_held, retriable) while another session holds it. For a batch, "
        "vam_lease acquire with a label, then release. Reads never need it.\n"
        "4. READ/WRITE: vam_core_get_param / vam_core_set_param (atom, storable, param). "
        "vam_core_describe_atom is paginated: no filter lists the atom's storables, storable "
        "lists one's params, a keyword without a storable finds which storable holds a param. "
        "vam_core_undo takes back your newest set_param / set_transform, guarded and read "
        "back; vam_core_checkpoint is the net for everything else.\n"
        "5. VERIFY BY EFFECT, never by ok=true: read back, vam_core_get_state (mode, freeze, "
        "panels, selection), vam_core_capture, vam_core_watch "
        "(mode sample / until over time; hold: did a write survive to the drawn frame). "
        "vam_core_vam_log shows VaM's own Error Log (e.g. a "
        "plugin compile failure after vam_core_plugin mode reload).\n"
        "6. POSING (live-verified; full list in docs/vam-posing-facts.md): apply a whole pose with "
        "vam_core_pose_apply -- one controller at a time gives a WRONG pose. Held controllers are "
        "springs, not welds; a hold spring is a param on the controller's own storable. Fingers "
        "are <Side>HandFingerControl params in degrees once <Side>HandControl.fingerControlMode "
        "is JSONParams. A fresh Person moves its own face and eyes (AutoExpressions, blinking): "
        "turn those off before comparing face states. Measure contact on anatomy "
        "(vam_core_list_body_parts), never on controller handles.\n"
        f"7. {audio} A url param takes a file, never a web address. Third-party plugin tools "
        "appear only once the user approves the plugin (vam_trust_list, then vam_trust_plugin "
        "when the user asks for it), and run as destructive.\n"
        "8. A tool missing from your list? Your client cached it at connect: vam_list_tools shows "
        "the live list and vam_invoke{name, arguments} calls one by name.\n"
        "9. PERMISSIONS are the user's client settings "
        "(github.com/holomancer/vam-mcp/blob/main/docs/PERMISSIONS.md). A call the client "
        "refused or the user declined is their decision: never route it around through "
        "vam_invoke or another tool. vam_invoke refuses the tools a client gates by name: "
        "vam_core_audio_output, vam_core_install_package, vam_core_camera_vr (the view in VR), "
        "vam_lease_human, vam_trust_plugin, vam_core_browser, "
        "vam_mcp_update and vam_adapter_vpb_tag_delete.\n"
        "10. UPDATES: when vam_health shows `update`, tell the user once (its `how` says what "
        "to do); call vam_mcp_update only when they ask.\n"
    )


#: P1-2: capture tools whose reply names an image file the hub returns inline.
IMAGE_TOOLS: frozenset[str] = frozenset({"vam_core_screenshot", "vam_core_zoom_shot"})
#: Largest file inlined. A 1280x720 JPEG is ~100-200 KB; a full-res PNG can pass this and is then
#: named instead (base64 adds a third, and clients cap a single image at a few MB).
MAX_INLINE_IMAGE_BYTES = 2 * 1024 * 1024
_IMAGE_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}


def _capture_images(
    router: HubRouter, name: str, arguments: Mapping[str, Any], content: Any
) -> list[types.ContentBlock]:
    """P1-2 (audit 01 I5, 02 C4): the image a capture tool wrote, as MCP image content.

    Read ONLY through the writable scope -- the same `WriteScope.validate` that guards the path
    the caller passed -- so a bridge reply naming a file outside it is never read. A burst's
    `strip` is preferred to its single `path`. Oversized or unreadable files are NAMED in a text
    block instead, never silently dropped.
    """
    if name == "vam_invoke":
        inner = arguments.get("arguments")
        name = str(arguments.get("name", ""))
        arguments = inner if isinstance(inner, Mapping) else {}
    # A merged capture tool is the member its mode names (review of Task 10 step 3, I-4).
    name = merges.member_for(name, arguments)
    if name not in IMAGE_TOOLS or not isinstance(content, Mapping):
        return []
    rel = content.get("strip") or content.get("path")
    scope = getattr(router.dispatcher, "write_scope", None)
    if not isinstance(rel, str) or not rel or scope is None:
        return []
    try:
        # A READ of what the capture wrote, which may be the hub's default screenshot folder.
        path = scope.validate(rel, hub_owned=True)
    except Exception:  # noqa: BLE001 -- out of scope or malformed: not ours to read
        return []
    mime = _IMAGE_MIME.get(path.suffix.lower())
    if mime is None or not path.is_file():
        return []
    size = path.stat().st_size
    if size > MAX_INLINE_IMAGE_BYTES:
        note = f"image not inlined: {rel} is {size} bytes (cap {MAX_INLINE_IMAGE_BYTES})"
        return [types.TextContent(type="text", text=note)]
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return [types.ImageContent(type="image", data=data, mime_type=mime)]


def hub_version() -> str:
    """vam-mcp's own version for `serverInfo` (P0-14). Without it the SDK reports ITS version.

    Imported at call time: the package `__init__` imports modules that import this one.
    """
    import vam_mcp

    return vam_mcp.__version__


class HubServer(Server[Any]):
    """The SDK ``Server``, but its DEFAULT initialization options say the tool list can change.

    P0-4: the SDK's own serving paths (the in-memory client, the runner, streamable HTTP) call
    ``create_initialization_options()`` with no arguments, so only a caller that remembered
    :func:`initialization_options` advertised ``listChanged`` -- and a legacy client ignores a
    notification the server never said it would send. Deriving it from the server itself makes
    every path agree. (The modern era derives it from ``subscriptions/listen`` instead.)

    It also carries NO OpenTelemetry middleware (D-041 amendment). The SDK installs one by
    default -- a span per message naming the method and tool, a no-op until an OTel SDK and
    exporter exist. If one ever did (an auto-instrumentation wrapper, a global OTEL_* config), this
    hub's traffic, which names the scenes and content of an adult game, would leave the machine
    with nobody having decided it should. Nothing here needs traces.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # By class NAME: the SDK does not export the class (it lives in a private module), and
        # tests/test_no_telemetry.py fails if a future SDK renames or drops it.
        self.middleware = [m for m in self.middleware if "OpenTelemetry" not in type(m).__name__]

    def create_initialization_options(
        self,
        notification_options: NotificationOptions | None = None,
        experimental_capabilities: dict[str, dict[str, Any]] | None = None,
        extensions: dict[str, dict[str, Any]] | None = None,
    ) -> InitializationOptions:
        return super().create_initialization_options(
            notification_options or NotificationOptions(tools_changed=True),
            experimental_capabilities,
            extensions,
        )


def initialization_options(server: Server[Any]) -> InitializationOptions:
    """What every hub server declares at ``initialize``: ITS TOOL LIST CAN CHANGE.

    The SDK default declares ``tools.listChanged = false``, and a client honours
    ``notifications/tools/list_changed`` only when the server said its list can change. With the
    default, every such notification was ignored: plugin tools registered mid-session (P0-4,
    list_changed.py) and a reattached proxy's refresh after the daemon was replaced -- found live
    2026-10-09, when a session kept a stale catalogue and never saw tools shipped since it
    connected (P7-04).
    """
    return server.create_initialization_options(NotificationOptions(tools_changed=True))


#: P1-3: how often an open tool call reports that it is still running.
PROGRESS_INTERVAL_SEC = 1.0


async def _with_progress(
    ctx: ServerRequestContext[Any], name: str, call: Awaitable[T], interval: float
) -> T:
    """Await ``call``, reporting elapsed time as progress every ``interval`` while it is open.

    P1-3 (audit 01 I6): a scene load can take minutes, `vam_lease acquire` waits up to 120 s, and
    plugin polling, waits and installs hold a call open too -- and the hub said nothing meanwhile,
    so a slow call looked like a hung one. One heartbeat here covers every one of them, rather than
    instrumenting each op. The SDK sends nothing when the client supplied no progress token, so a
    client that did not ask pays one sleeping task. Elapsed time strictly increases (the spec's
    MUST), and the ticker is cancelled before the result is returned, so nothing follows it (the
    other MUST). It does not extend the client's own timeout.
    """
    started = time.monotonic()

    async def tick() -> None:
        while True:
            await anyio.sleep(interval)
            elapsed = time.monotonic() - started
            try:
                await ctx.session.report_progress(
                    elapsed, None, f"{name}: still running ({elapsed:.0f} s)"
                )
            except Exception:  # noqa: BLE001 - a lost progress channel must not fail the call
                logger.debug("progress for %s could not be sent; stopping the heartbeat", name)
                return

    error: Exception | None = None
    async with anyio.create_task_group() as tg:
        tg.start_soon(tick)
        try:
            result = await call
        except Exception as exc:  # noqa: BLE001 - re-raised below, unwrapped by the task group
            error = exc
        tg.cancel_scope.cancel()
    if error is not None:
        raise error
    return result


def _error_text(exc: HubToolError) -> str:
    """The message, plus the failing op's own content when it had any.

    An error that says "see availableTypes" and does not carry them is worse than one that says
    nothing: it sends the agent looking for a field that was deleted between the op and the reply
    (P3-17). Serialisation failures are swallowed -- a diagnostic that cannot be rendered must not
    replace the error the caller was actually given.
    """
    message = str(exc)
    # Audit 2026-11-12 (01 I3, 02 C2): the D-011 category and whether a retry can help used to be
    # dropped here -- SPEC section 4 promised both. A stable `[category; retriable]` prefix an agent
    # can branch on. No category means none is claimed.
    category = getattr(exc, "category", None)
    if category:
        retriable = is_retriable(category)
        message = f"[{category}; {'retriable' if retriable else 'not retriable'}] {message}"
    details = getattr(exc, "details", None)
    if details in (None, "", {}, []):
        return message
    try:
        rendered = json.dumps(details, default=str, sort_keys=True)
    except (TypeError, ValueError):
        return message
    return f"{message} | details: {rendered}"


def _error_structure(exc: HubToolError) -> dict[str, Any]:
    """P1-1 (a): the error's fields as structure -- the same category/retriable the text prefix
    encodes (computed the same way, so the two cannot disagree), the bare message, and any
    details. Audit 02 sec 3.8's fix for the category a client had to parse out of prose."""
    category = getattr(exc, "category", None) or None
    structure: dict[str, Any] = {
        "category": category,
        "retriable": is_retriable(category),
        "message": str(exc),
    }
    details = getattr(exc, "details", None)
    if details not in (None, "", {}, []):
        structure["details"] = _jsonable(details)
    return structure


#: P1-1 (b): what every result is guaranteed to be once P1-1 (a) wraps it. CORRECTED by P1-1 (c):
#: the SDK does NOT check a returned CallToolResult against this server-side -- the CLIENT validates
#: and raises a protocol error. So a tool with a field-level schema (P1-1 c) is checked by the hub
#: itself (`_schema_mismatch`), after its quoted primitives are typed (output_types.coerce).
OBJECT_OUTPUT_SCHEMA: dict[str, Any] = {"type": "object"}


def _listed_schema(tool: Any) -> dict[str, Any]:
    """A plugin's input schema with every `title`/`description` string cleaned (spec 3b)."""
    schema = tool.input_schema or {"type": "object"}
    if getattr(tool, "kind", None) is not ProviderKind.PLUGIN:
        return schema
    return _cleaned_schema_text(schema)


def _cleaned_schema_text(schema: dict[str, Any]) -> dict[str, Any]:
    """A plugin schema with every `title`/`description` string cleaned (spec 3b)."""

    def clean(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                k: clean_prose(v)
                if k in ("title", "description") and isinstance(v, str)
                else clean(v)
                for k, v in node.items()
            }
        if isinstance(node, list):
            return [clean(v) for v in node]
        return node

    return clean(schema)  # type: ignore[no-any-return]


def _plugin_output_schema(declared: dict[str, Any]) -> dict[str, Any] | None:
    """An APPROVED plugin's declared output schema as the hub publishes it (spec 7, Task 11): an
    allow-listed rebuild, or None for the object guarantee (see vam_mcp.plugin_schema)."""
    return publishable_output_schema(declared).schema


def _output_schema(tool: Any) -> dict[str, Any]:
    """A first-party tool's own declared schema when it has one, else the object guarantee. A
    third-party plugin's is published only through `_plugin_output_schema` (and only an approved
    plugin's tools are listed at all)."""
    declared = getattr(tool, "output_schema", None)
    if not isinstance(declared, dict):
        return OBJECT_OUTPUT_SCHEMA
    if getattr(tool, "kind", None) is not ProviderKind.PLUGIN:
        return declared
    return _plugin_output_schema(declared) or OBJECT_OUTPUT_SCHEMA


def _schema_mismatch(value: Any, schema: dict[str, Any]) -> str | None:
    """Why ``value`` does not satisfy ``schema`` (path + reason), or None when it does."""
    try:
        jsonschema.validate(value, schema)
    except jsonschema.ValidationError as e:
        where = "/".join(str(p) for p in e.absolute_path) or "(root)"
        return f"{where}: {e.message}"
    except RecursionError:
        return "(root): the value is nested too deeply to check"
    return None


#: A plugin schema mismatch quotes the plugin's own value (review of Task 11, M-9): capped.
MISMATCH_MAX_LEN = 300


def _capped(text: str) -> str:
    cleaned = clean_prose(text)
    if len(cleaned) <= MISMATCH_MAX_LEN:
        return cleaned
    return cleaned[:MISMATCH_MAX_LEN] + "..."


def _published_tool(router: Any, name: str) -> Any:
    for tool in router.published_tools():
        if tool.name == name:
            return tool
    return None


def _published_output_schema(router: Any, name: str) -> dict[str, Any]:
    """The outputSchema this tool is PUBLISHED with (the one the SDK enforces), so the coercion and
    the enforcement read the same schema."""
    tool = _published_tool(router, name)
    return _output_schema(tool) if tool is not None else OBJECT_OUTPUT_SCHEMA


def _structured(content: Any) -> dict[str, Any]:
    """P1-1 (a): MCP structured content must be an OBJECT. A dict result is used as-is; anything
    else (get_param's bare value, a list) is wrapped as {"result": value}."""
    if isinstance(content, dict):
        return _jsonable(content)  # type: ignore[no-any-return]
    return {"result": _jsonable(content)}


def _jsonable(value: Any) -> Any:
    """Round-trip through JSON with the same `default=str` the text uses, so the structure and the
    text describe the same values (a Path or datetime becomes the same string in both)."""
    return json.loads(json.dumps(value, default=str))


def _as_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return json.dumps(content, default=str)


def build_server(
    registry: ProviderRegistry, transport: VamTransport, *, name: str = "vam-mcp"
) -> Server[Any]:
    """Build a low-level MCP ``Server`` for the registry's tools, routing calls to the transport."""

    async def on_list_tools(
        ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        # Only client-facing fields emitted; permission/requires_polling stay hub-internal (D-016).
        listed = registry.list_tools()
        names = {tool.name for tool in listed}
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name=tool.name,
                    title=tool.title,
                    description=tool.description,
                    input_schema=tool.input_schema or {"type": "object"},
                    annotations=tool_annotations(tool, names),
                )
                for tool in listed
            ]
        )

    async def on_call_tool(
        ctx: ServerRequestContext[Any], params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        name = params.name
        response = await transport.call(name, dict(params.arguments or {}))
        if not response.ok:
            # Returned, not raised (P0-9): SDK 2.x masks a raised error for modern clients.
            return types.CallToolResult(
                content=[
                    types.TextContent(type="text", text=response.error or f"tool {name!r} failed")
                ],
                is_error=True,
            )
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=_as_text(response.content))]
        )

    return HubServer(
        name, version=hub_version(), on_list_tools=on_list_tools, on_call_tool=on_call_tool
    )


def build_gated_server(
    router: HubRouter,
    *,
    principal: str = "agent",
    client_id: str = "agent",
    name: str = "vam-mcp",
    list_changed: ToolListAttachment | None = None,
    progress_interval: float = PROGRESS_INTERVAL_SEC,
) -> Server[Any]:
    """Build an MCP ``Server`` that routes every call through the SAFETY-GATED :class:`HubRouter`.

    Unlike :func:`build_server` (the pre-safety skeleton that calls the transport directly), this
    dispatches each tool to its gated ``CoreDispatcher`` path; a guardrail denial (``HubToolError``)
    surfaces to the client as a tool error. ``principal``/``client_id`` identify the session (the
    daemon builds one server per attached proxy, so identity rides in this closure -- never in the
    SDK's per-request session, which 2.x rebuilds per message; audit 07 sec 7).

    P2-1 (D-041): the SDK 2.x low-level ``Server``, handlers passed as ``on_*`` arguments that take
    ``(ctx, params)`` and return full result models.
    """

    def note(ctx: ServerRequestContext[Any]) -> None:
        # P0-4: a legacy connection's session is recorded from its first request, so a tool-list
        # change can be sent to it later (list_changed.py).
        if list_changed is not None:
            list_changed.note(ctx)

    async def on_list_tools(
        ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        note(ctx)
        # Third-party tools stay INVISIBLE until opted in (see HubRouter.is_tool_visible):
        # a manifest description is attacker text, and listing it is already exposure.
        # router.published_tools is ALSO what vam_list_tools and vam_health count (F1).
        # Annotations (audit P0-1): without them the spec defaults made every tool, reads
        # included, look destructive and open-world to the client.
        published = router.published_tools()
        names = {t.name for t in published}
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name=t.name,
                    # A plugin's title and description were cleaned and capped as its manifest was
                    # read (manifest.py via untrusted_text.neutralize); its schema text is not.
                    title=t.title,
                    description=t.description,
                    input_schema=_listed_schema(t),
                    output_schema=_output_schema(t),
                    annotations=tool_annotations(t, names),
                )
                for t in published
            ]
        )

    async def on_call_tool(
        ctx: ServerRequestContext[Any], params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        note(ctx)
        # Review of P2-1 (finding 1, Critical): 1.x's decorator turned ANY exception into an isError
        # result. 2.x does not: an unexpected one became a code-0 JSON-RPC error (legacy) or a bare
        # "Internal server error" (modern), the message and category lost. Every exception is
        # RETURNED -- the last line of D-041's "errors are returned, never raised".
        try:
            return await _with_progress(ctx, params.name, _call_tool(params), progress_interval)
        except Exception as unexpected:  # noqa: BLE001
            logger.exception("tool %s raised", params.name)
            # Review M9: an unexpected exception's message can carry anything (a plugin's reply,
            # a file name), so it is scanned like every refusal before the client sees it.
            exc = _scanned_error(
                params.name,
                HubToolError(
                    f"{params.name}: {type(unexpected).__name__}: {unexpected}",
                    D011Category.INTERNAL.value,
                ),
            )
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=_error_text(exc))],
                structured_content=_error_structure(exc),
                is_error=True,
            )

    async def _call_tool(params: types.CallToolRequestParams) -> types.CallToolResult:
        name = params.name
        arguments: dict[str, Any] = dict(params.arguments or {})
        try:
            try:
                scanned = await router.route_scanned(principal, client_id, name, arguments)
                content = attach(scanned)
            except CoreToolError as caller_error:
                # P1-1 (a), found by the stdio transcript: a caller error (unknown tool, bad
                # argument) used to escape to the SDK, which rendered it as bare text with no
                # category. It is a categorised tool error like every other refusal.
                category = (
                    D011Category.NOT_FOUND
                    if isinstance(caller_error, UnknownToolError)
                    else D011Category.BAD_REQUEST
                )
                # Review M9: scanned like every refusal (its message often echoes the argument).
                raise _scanned_error(
                    name, HubToolError(str(caller_error), category.value)
                ) from caller_error
        except HubToolError as exc:
            # The error TEXT is all the agent ever sees, so the diagnostic is appended (P3-17).
            # RETURNED as an explicit is_error result, never raised (P0-9, D-041): on SDK 2.x a
            # raised error reaches modern clients as a masked "Internal server error", which would
            # erase the message and its [category; retriable] prefix.
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=_error_text(exc))],
                structured_content=_error_structure(exc),
                is_error=True,
            )
        # P1-1 (a): the same JSON text, first (back-compat), PLUS the result as structure. P1-1 (c):
        # a tool with a FIELD-LEVEL schema gets its declared primitives typed, and its text is
        # rendered from that same structure so the two cannot disagree.
        # A call through vam_invoke is typed -- and self-checked -- with its TARGET's published
        # schema, so the route a stale client is told to use answers exactly like the direct call.
        target = arguments.get("name") if name == "vam_invoke" else None
        typed_as = target if isinstance(target, str) and target else name
        schema = _published_output_schema(router, typed_as)
        structured = coerce(_structured(content), schema)
        if scanned.untrusted and not isinstance(content, dict):
            # A bare value or a list cannot carry `untrusted` itself: its provenance rides beside
            # it in the structured content (pre-launch spec 3b), the text keeps the plain value.
            structured = {**structured, "untrusted": scanned.untrusted}
        published = _published_tool(router, typed_as)
        # A plugin with a published schema is checked WHATEVER it returned (spec 7): the client
        # enforces that schema too, so an unchecked mismatch would fail the call client-side.
        plugin_typed = (
            published is not None
            and getattr(published, "kind", None) is ProviderKind.PLUGIN
            and schema is not OBJECT_OUTPUT_SCHEMA
        )
        typed = (isinstance(content, dict) and bool(schema.get("properties"))) or plugin_typed
        if plugin_typed:
            mismatch = _schema_mismatch(structured, schema)
            if mismatch is not None:
                plugin_error = HubToolError(
                    f"{typed_as}: the plugin's result did not match the output schema it "
                    f"declared ({_capped(mismatch)}); the hub will not pass on a result its "
                    "schema does not describe. The raw result is in details.raw. The plugin may "
                    "already have "
                    "acted: check its effect before retrying.",
                    D011Category.PROVIDER_ERROR.value,
                    {"raw": _jsonable(content)},
                )
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=_error_text(plugin_error))],
                    structured_content=_error_structure(plugin_error),
                    is_error=True,
                )
        elif typed:
            # Found by test: the SDK does NOT check a returned CallToolResult against outputSchema
            # -- the CLIENT does, and raises a protocol error the agent never sees as a result. So
            # the hub checks its own output and turns a mismatch (a declared number the bridge sent
            # as "NaN") into a categorised, readable error instead.
            mismatch = _schema_mismatch(structured, schema)
            if mismatch is not None:
                # Review of P1-1 (c): never erase the data, and say whether the op already WROTE --
                # a NaN after a set_transform means the move HAPPENED, and an agent told only
                # "error" retries it (a second dpos moves it again).
                call_args = arguments.get("arguments") if typed_as != name else arguments
                call_args = call_args if isinstance(call_args, Mapping) else {}
                # A merged tool writes if the member its mode names writes (review M-1).
                member, member_args = merges.dispatched(typed_as, call_args)
                spec = CORE_TOOLS.get(member)
                applied = bool(spec is not None and spec.writes) and not is_read_call(
                    member, member_args
                )
                said = (
                    " The operation WAS applied (this tool writes) -- check its effect before "
                    "retrying."
                    if applied
                    else " Nothing was changed (a read)."
                )
                schema_error = HubToolError(
                    f"{typed_as}: the result did not match its declared output schema "
                    f"({mismatch}); "
                    "the hub will not pass on a value of the wrong type. The raw result is in "
                    f"details.raw.{said}",
                    D011Category.INTERNAL.value,
                    {"raw": _jsonable(content), "applied": applied},
                )
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=_error_text(schema_error))],
                    structured_content=_error_structure(schema_error),
                    is_error=True,
                )
        return types.CallToolResult(
            content=[
                types.TextContent(
                    type="text", text=json.dumps(structured) if typed else _as_text(content)
                ),
                *_capture_images(router, name, arguments, content),
            ],
            structured_content=structured,
        )

    # --- §16 discoverability: Resources (capability-map + health) + a usage-guide Prompt ---

    async def on_list_resources(
        ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
    ) -> types.ListResourcesResult:
        note(ctx)
        return types.ListResourcesResult(
            resources=[
                types.Resource(
                    uri=CAPABILITIES_URI,
                    name="VaM capabilities",
                    description="Providers + tools on this hub (discover without a bulk dump).",
                    mime_type="application/json",
                ),
                types.Resource(
                    uri=HEALTH_URI,
                    name="VaM health",
                    description=(
                        "Live hub status: connected? provider/tool counts, capability level."
                    ),
                    mime_type="application/json",
                ),
            ]
        )

    async def on_read_resource(
        ctx: ServerRequestContext[Any], params: types.ReadResourceRequestParams
    ) -> types.ReadResourceResult:
        note(ctx)
        target = str(params.uri).rstrip("/")
        if target not in (CAPABILITIES_URI, HEALTH_URI):
            # A protocol error with a real code: a plain raise is masked on modern connections.
            raise MCPError(types.INVALID_PARAMS, f"unknown resource: {target}")
        try:
            if target == CAPABILITIES_URI:
                caps = await router.route(principal, client_id, "vam_list_capabilities", {})
                tools = await router.route(principal, client_id, "vam_list_tools", {})
                text = json.dumps({"capabilities": caps, "tools": tools}, default=str)
            else:
                text = json.dumps(
                    await router.route(principal, client_id, "vam_health", {}), default=str
                )
        except HubToolError as exc:
            # Review of P2-1: an escaping HubToolError became code 0 (legacy) or was masked
            # (modern). A protocol error carrying the hub's own text survives both.
            raise MCPError(types.INTERNAL_ERROR, _error_text(exc)) from exc
        return types.ReadResourceResult(
            contents=[
                types.TextResourceContents(uri=params.uri, mime_type="application/json", text=text)
            ]
        )

    async def on_list_prompts(
        ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
    ) -> types.ListPromptsResult:
        note(ctx)
        return types.ListPromptsResult(
            prompts=[
                types.Prompt(
                    name=USAGE_GUIDE_PROMPT,
                    description="How to drive VaM safely: discovery, the lease, two-call ops.",
                )
            ]
        )

    async def on_get_prompt(
        ctx: ServerRequestContext[Any], params: types.GetPromptRequestParams
    ) -> types.GetPromptResult:
        note(ctx)
        if params.name != USAGE_GUIDE_PROMPT:
            raise MCPError(types.INVALID_PARAMS, f"unknown prompt: {params.name}")
        return types.GetPromptResult(
            description="VaM hub usage guide",
            messages=[
                types.PromptMessage(
                    role="user",
                    content=types.TextContent(type="text", text=build_instructions(router)),
                )
            ],
        )

    return HubServer(
        name,
        version=hub_version(),
        instructions=build_instructions(router),
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
        on_list_resources=on_list_resources,
        on_read_resource=on_read_resource,
        on_list_prompts=on_list_prompts,
        on_get_prompt=on_get_prompt,
        on_subscriptions_listen=list_changed.listen if list_changed is not None else None,
    )

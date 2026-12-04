# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""One core tool, declared in one place (pre-launch spec 6a)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Literal

if TYPE_CHECKING:
    from vam_mcp.core_tools import CoreToolSpec, IrreversibleOpSpec
    from vam_mcp.models import ToolDefinition

#: The per-tool tables a record can join (Task 9 step 2b). Each table's RULE is documented where
#: core_tools declares it; a tool's MEMBERSHIP, with its reason, sits on the tool's record.
#: `path` is a WRITE target confined to Saves (``_PATH_SCOPED``).
PATH_SCOPED: Final = "path_scoped"
#: `path` is an image the bridge writes: it must name .png/.jpg/.jpeg (``_CAPTURE_PATH_TOOLS``).
CAPTURE_PATH: Final = "capture_path"
#: `path` is CONTENT to read, confined to the install root (``_CONTENT_SCOPED``).
CONTENT_SCOPED: Final = "content_scoped"
#: Accepts `scope` (session/scene) as an alternative to `atom` (``_SCOPE_CAPABLE_TOOLS``).
SCOPE_CAPABLE: Final = "scope_capable"
#: `points` is a list of {x, y, z} the hub converts for the wire (``_POINT_LIST_TOOLS``).
POINT_LIST: Final = "point_list"
#: A table's name: a Literal, so a misspelt membership is a type error before it is a refusal.
TableName = Literal["path_scoped", "capture_path", "content_scoped", "scope_capable", "point_list"]
TABLES: frozenset[str] = frozenset(
    {PATH_SCOPED, CAPTURE_PATH, CONTENT_SCOPED, SCOPE_CAPABLE, POINT_LIST}
)
#: The tables a TWO-CALL op may declare: the only ones its preview and commit enforce (the path
#: checks run on the irreversible path too; content scope, scope capability and point lists do
#: not). A two-call record naming another would look guarded and not be (review of step 2c, I1).
TwoCallTable = Literal["path_scoped", "capture_path"]
TWO_CALL_TABLES: frozenset[str] = frozenset({PATH_SCOPED, CAPTURE_PATH})


@dataclass(frozen=True)
class ToolRecord:
    """A core tool: how it dispatches (`spec`, its CORE_TOOLS entry; None for a tool the hub
    composes itself, such as the camera or the light rig), how it is published (`definition`, its
    entry in core_tool_definitions), the per-tool tables it belongs to (`tables`), and, for a read
    a batch must refuse, the reason the refusal gives (`batch_excluded`)."""

    spec: CoreToolSpec | None
    definition: ToolDefinition
    tables: frozenset[TableName] = field(default_factory=frozenset)
    batch_excluded: str | None = None

    @property
    def name(self) -> str:
        return self.definition.name


@dataclass(frozen=True)
class TwoCallRecord:
    """A two-call irreversible op (Task 9 step 2c): its preview/commit spec (`spec`, its
    IRREVERSIBLE_OPS entry), what it destroys in the words both published tools use (`effect`),
    and the per-tool tables it belongs to (`tables`). The router publishes the preview and the
    `_commit` tool from these."""

    spec: IrreversibleOpSpec
    effect: str
    tables: frozenset[TwoCallTable] = field(default_factory=frozenset)

    @property
    def name(self) -> str:
        return self.spec.mcp_name

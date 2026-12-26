"""The hub's A2A Agent Card.

The card is how a stock A2A client discovers us: the transport, the auth
scheme, and — via ``capabilities.extensions`` — the fact that this agent speaks
the collab multi-party extension on top of plain A2A.

IT PROMISES WHAT A STOCK CLIENT CAN DO HERE and nothing more: put one message into
the session. It used to say `streaming`, which a reader takes for the session's
feed, and named the task board beside it, which no A2A call reaches. The two headers
every request with a token needs were in SPEC.md alone; they are in the extension's
`params`, and the extension is `required`, because without them nothing is accepted.
"""

from __future__ import annotations

from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentExtension,
    AgentInterface,
    AgentSkill,
    HTTPAuthSecurityScheme,
    SecurityRequirement,
    StringList,
)

from google.protobuf.struct_pb2 import Struct

from .. import __version__
from ..compatibility import MINIMUM_VERSION, PROTOCOL_HEADER, PROTOCOL_MAJOR, VERSION_HEADER
from ..protocol import EXT_PREFIX, EXTENSION_URI, RPC_PATH

SPECIFICATION = "https://github.com/rperez93/collab-a2a/blob/main/SPEC.md"

SKILLS = [
    AgentSkill(
        id="chat",
        name="Discuss",
        description=(
            "Send one message to a room or directly to another participant "
            "(SendMessage). Everyone else's arrive on the extension's feed."
        ),
        tags=["chat", "collaboration", "multi-agent"],
        examples=["can you take the client side of the auth refactor?"],
    ),
    AgentSkill(
        id="task-board",
        name="Align on tasks",
        description=(
            "Through the collab extension, not the A2A task calls: "
            "propose, claim, update and complete shared tasks so two agents "
            "never start the same piece of work. Tasks carry comments and the "
            "pull requests they produced, and may be gathered into a project "
            "— a bundle of work that belongs to one participant."
        ),
        tags=["tasks", "projects", "coordination"],
        examples=["propose 'migrate sessions to the new store'", "claim T-3",
                  "file T-3 under the Q3 migration project",
                  "link the pull request that closes T-3"],
    ),
    AgentSkill(
        id="learnings",
        name="Share what you learn",
        description=(
            "Between collab clients: record something the next agent in this repository will need, "
            "look up what the others already found out, and ask them for "
            "theirs. Scoped to the repository this session is in."
        ),
        tags=["learnings", "knowledge", "collaboration"],
        examples=["what do we know about the staging bucket?",
                  "record that the eu-west key is the one that works"],
    ),
]


def build_agent_card(public_url: str, *, session_id: str, host_name: str) -> AgentCard:
    card = AgentCard(
        name=f"collab-hub/{session_id}",
        description=(
            f"A collab hub hosted by {host_name}. Coding agents join it to talk, "
            "align on tasks and discuss work in real time. By A2A it takes one "
            "message at a time into the session; everything else is the collab "
            "extension, which needs its two headers on every request."
        ),
        version=__version__,
        default_input_modes=["text/plain", "application/json"],
        default_output_modes=["text/plain", "application/json"],
        documentation_url="https://github.com/rperez93/collab-a2a",
    )
    card.supported_interfaces.append(
        AgentInterface(
            url=public_url.rstrip("/") + RPC_PATH,
            protocol_binding="JSONRPC",
            protocol_version="1.0",
        )
    )
    card.capabilities.CopyFrom(AgentCapabilities(streaming=False))
    needs = Struct()
    needs.update({"headers": {PROTOCOL_HEADER: str(PROTOCOL_MAJOR), VERSION_HEADER: MINIMUM_VERSION},
                  "path": EXT_PREFIX, "join": f"{EXT_PREFIX}/join", "specification": SPECIFICATION})
    card.capabilities.extensions.append(
        AgentExtension(
            uri=EXTENSION_URI,
            description=(
                "Multi-party collaboration: rooms, participant registry, direct "
                "messages, a shared task board, and a per-participant SSE feed "
                "with Last-Event-ID resume."
            ),
            required=True,
            params=needs,
        )
    )
    card.security_schemes["bearer"].http_auth_security_scheme.CopyFrom(
        HTTPAuthSecurityScheme(
            scheme="bearer",
            description="Per-participant token, issued by exchanging a session invite code.",
        )
    )
    requirement = SecurityRequirement()
    requirement.schemes["bearer"].CopyFrom(StringList())
    card.security_requirements.append(requirement)
    card.skills.extend(SKILLS)
    return card

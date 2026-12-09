"""Voice module: the realtime call runtime — ports, session orchestration, providers.

Spec 0004 strangles the call runtime out of ``voiceai/agent_manager/task_manager.py``
into this package. Cross-module, this package imports from ``voiceai.modules.agents``
only names exported through its ``__init__.__all__`` (AGENTS.md §3.1, bridge 4), and
only files under ``adapters/`` may import legacy packages (bridge 1) — both enforced
mechanically by ``tests/arch/test_layer_contract.py``.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from voiceai.modules import ModuleDef
from voiceai.modules.voice.constants import MODULE_NAME
from voiceai.modules.voice.controller import router
from voiceai.modules.voice.errors import (
    LlmError,
    PlaceCallError,
    S2SError,
    SynthesisError,
    TalkoPartnerExistsError,
    TranscriptionError,
    UnknownComponentLabelError,
    UnknownTalkoPartnerError,
    VoiceComponentError,
    VoiceError,
)
from voiceai.modules.voice.models import (
    PlacedCall,
    TalkoPartnerConfig,
)
from voiceai.modules.voice.ports import (
    ActiveTranscriberProbePort,
    AgentBrainPort,
    CallInputPort,
    CallOutputPort,
    GraphBrainPort,
    LlmPort,
    MarkLedgerPort,
    S2SPort,
    SequenceGatePort,
    SynthesisPoolPort,
    SynthesisPort,
    TranscriptionPoolPort,
    TranscriptionPort,
    WelcomeStateSetterPort,
)
from voiceai.modules.voice.ports.outbound import DialOutcome, OutboundDialPort, PartnerPreview
from voiceai.modules.voice.providers.builtin import register_builtin_providers
from voiceai.modules.voice.repository import PlaceCallRepository, VoicePlaceCallRepository
from voiceai.modules.voice.schemas import VoiceContract
from voiceai.modules.voice.service import VoiceCallService

if TYPE_CHECKING:  # pragma: no cover - annotation only; the container arrives at call time
    pass

#: Mounted by the app factory under the API prefix. Carries the flagged WS route
#: (dark unless ``Environment.voice_ws_enabled`` — spec 0004 B14); mounting it changes
#: nothing observable while the flag is off (the A1 precedent).


MODULE: ModuleDef = ModuleDef(
    name=MODULE_NAME,
    router=router,
    owner_squad="squad-voice",
    slack_channel="#squad-voice",
    runbook_path="voiceai/modules/voice/RUNBOOK.md",
    # Interim ceiling (spec 0019): M2/M3/M5 split this module; only ratchets down.
    # Bumped per M5 move (verbatim; net positive until TaskManager regions
    # retire the legacy side — specs 0032-0037); slices after this one must
    # bring it back down as regions leave TaskManager.
    # Bumped for spec-0042 (runtime wiring + recording report + tests).
    # Bumped for spec-0044 (hybrid leg pins).
    # Bumped for spec-0047 (inbound lookup + webhook + screening + tests).
    # Bumped for the ?leg=browser flag restoration + 4404 warning (controller,
    # constants, regression pins): +50, ratchet back with the next slice.
    # Bumped for the placed-row platform mirror (adapter, service, controller,
    # regression pins): +150, ratchet back with the next slice.
    # Bumped for the partner_id_hint AI-agent-DID fallback (adapter, service,
    # regression pins): +100, ratchet back with the next slice.
    # Bumped for spec-0055 (S2S carrier pacing: pacer + flush + wiring): +100,
    # ratchet back with the next slice.
    # Bumped for spec-0056 (tools executor port seam: +1 adapter file): +200,
    # ratchet back with the next slice.
    # Bumped for the pstn-cdr webhook (talko's Piopiy/TeleCMI CDR relay —
    # constants, schema, controller route, regression pins): +100, ratchet
    # back with the next slice.
    max_lines=50700,
)

# Register built-in providers at module load time (spec 0065)
try:
    asyncio.get_running_loop().create_task(register_builtin_providers())
except RuntimeError:
    asyncio.run(register_builtin_providers())

__all__ = [
    "MODULE",
    "ActiveTranscriberProbePort",
    "AgentBrainPort",
    "CallInputPort",
    "CallOutputPort",
    "GraphBrainPort",
    "LlmError",
    "LlmPort",
    "MarkLedgerPort",
    "OutboundDialPort",
    "PartnerPreview",
    "S2SError",
    "S2SPort",
    "SequenceGatePort",
    "SynthesisError",
    "SynthesisPoolPort",
    "SynthesisPort",
    "DialOutcome",
    "PlaceCallError",
    "PlacedCall",
    "TalkoPartnerConfig",
    "TalkoPartnerExistsError",
    "TranscriptionError",
    "TranscriptionPoolPort",
    "TranscriptionPort",
    "PlaceCallRepository",
    "UnknownComponentLabelError",
    "UnknownTalkoPartnerError",
    "VoiceCallService",
    "VoiceContract",
    "VoicePlaceCallRepository",
    "VoiceComponentError",
    "VoiceError",
    "WelcomeStateSetterPort",
]

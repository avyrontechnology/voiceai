# lead_lists README

CSV-sourced campaign audiences for the dialer (Feature 1, Obotaai/Makunai
feature-parity effort). Mongo-native by design — no Postgres anywhere in
this codebase: dedup of a repeated phone within one CSV upload is resolved
in the service per `duplicate_option` (`skip`/`overwrite`/`clone`), standing
in for the compound-unique-index a relational design would use.

v1 scope is CSV-upload + `snapshot` sync only: no DNC filtering (Obotaai has
no DNC service yet — surfaced loudly in the UI, never silently skipped) and
no CRM-audience import (no CRM-sync source exists yet). A list materializes
into a `Batch`'s dial entries through `LeadListsService.materialize_entries`,
called from `voiceai.platform`'s batch-create hook — never the reverse
import, since `voiceai.platform` is legacy from this module's side of the
AGENTS.md §3.1 layer contract.

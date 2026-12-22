#!/usr/bin/env bash
# Register the engine's outcome webhook with Talko for one partner and hand the signing secret to the engine.
#
#   scripts/register_outcome_webhook.sh <partner_id> [public_engine_url]
#
# Run on the server from the compose directory (default /opt/prod). Safe to run again: Talko's config is
# brought to the right url, and the partner's entry in CAMPAIGN_OUTCOME_SECRETS is replaced, never duplicated.
# The secret travels talko-api -> pipe -> env file; it is never printed, logged or put in an argument.
set -euo pipefail

PARTNER="${1:?usage: register_outcome_webhook.sh <partner_id> [public_engine_url]}"
BASE="${2:-https://engine.143-110-255-238.sslip.io}"
ENV_FILE="${ENV_FILE:-.env.voiceai}"
URL="${BASE%/}/api/v1/campaigns/outcomes"

[[ "$PARTNER" =~ ^[A-Za-z0-9_-]{1,64}$ ]] || { echo "partner id has unexpected characters" >&2; exit 2; }
[[ "$URL" == https://* ]] || { echo "the webhook url must be https" >&2; exit 2; }
[[ -f "$ENV_FILE" ]] || { echo "$ENV_FILE not found (run from the compose directory)" >&2; exit 2; }

docker compose exec -T talko-api python3 scripts/partner_webhook_secret.py ensure "$PARTNER" "$URL"

backup="$ENV_FILE.bak.$(date +%Y%m%d%H%M%S)"
cp -p "$ENV_FILE" "$backup"

# The entry arrives on stdin; the python edit never echoes it.
docker compose exec -T talko-api python3 scripts/partner_webhook_secret.py export "$PARTNER" \
  | PARTNER="$PARTNER" ENV_FILE="$ENV_FILE" python3 -c '
import os, sys
entry = sys.stdin.read().strip()
partner, path = os.environ["PARTNER"], os.environ["ENV_FILE"]
if not entry.startswith(partner + ":") or len(entry) <= len(partner) + 1:
    sys.exit("no secret received; env file left unchanged")
lines = open(path).read().splitlines()
key = "CAMPAIGN_OUTCOME_SECRETS"
current = ""
rest = []
for line in lines:
    if line.startswith(key + "="):
        current = line.split("=", 1)[1]
    else:
        rest.append(line)
kept = [e for e in (x.strip() for x in current.split(",")) if e and not e.startswith(partner + ":")]
rest.append(key + "=" + ",".join(kept + [entry]))
open(path, "w").write("\n".join(rest) + "\n")
print("secret list updated:", len(kept) + 1, "entr" + ("y" if len(kept) == 0 else "ies"))
'

docker compose up -d --no-deps voiceai-engine
echo "done: backup at $backup; engine recreated"

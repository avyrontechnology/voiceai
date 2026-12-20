"""Entry point: `python -m voiceai.modules.campaigns.worker` (one replica; scale by running more)."""

from __future__ import annotations

import asyncio
import signal
import uuid

from voiceai.common.logger import get_logger
from voiceai.core.db import create_db
from voiceai.core.environment import Environment, load_environment
from voiceai.core.redis import create_redis_cache
from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.adapters.memory import AllowAll, FakeTrunk
from voiceai.modules.campaigns.adapters.mongo import (
    MongoAttemptStore,
    MongoCampaignStore,
    MongoIndexes,
    MongoRecipientStore,
)
from voiceai.modules.campaigns.adapters.redis_lease import RedisLeaseStore
from voiceai.modules.campaigns.adapters.system import SystemClock, UuidIds
from voiceai.modules.campaigns.adapters.talko_dial import TalkoDialProvider
from voiceai.modules.campaigns.ports import DialProvider
from voiceai.modules.campaigns.worker.dialer import Dialer
from voiceai.modules.campaigns.worker.loop import WorkerLoop

logger = get_logger(C.MODULE_NAME)


def _talko_provider(env: Environment) -> DialProvider:
    """Real carrier path: Talko PlaceCall over gRPC (needs TALKO_GRPC_HOST)."""
    if not env.talko_grpc_host:
        raise SystemExit("CAMPAIGN_DIAL_PROVIDER=talko needs TALKO_GRPC_HOST")
    from voiceai.grpc_client.client_services.partner_telephony_client import get_talko_partner_telephony_client

    return TalkoDialProvider(get_talko_partner_telephony_client())


async def main() -> None:
    """Wire adapters from the environment and run until SIGTERM/SIGINT."""
    env = load_environment()
    if env.db_backend != "mongo":
        raise SystemExit("campaign worker needs DB_BACKEND=mongo")
    if env.campaign_dial_provider not in ("fake", "talko"):
        raise SystemExit("CAMPAIGN_DIAL_PROVIDER must be `fake` or `talko`")
    redis = create_redis_cache(env)
    if redis is None:
        raise SystemExit("campaign worker needs a Redis URL for shard leases")
    db = create_db(env)
    indexes = MongoIndexes(db)
    campaigns, recipients, attempts = (
        MongoCampaignStore(db, indexes),
        MongoRecipientStore(db, indexes),
        MongoAttemptStore(db, indexes),
    )
    clock, ids, stub = SystemClock(), UuidIds(), AllowAll()
    trunk: DialProvider = FakeTrunk() if env.campaign_dial_provider == "fake" else _talko_provider(env)
    dialer = Dialer(campaigns, recipients, attempts, trunk, stub, stub, clock, ids)
    loop = WorkerLoop(
        f"worker-{uuid.uuid4().hex[:8]}",
        campaigns,
        recipients,
        dialer,
        RedisLeaseStore(redis),
        clock,
        ids,
        env.campaign_claim_batch,
    )
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    logger.info("campaign worker started", extra={"owner": loop.owner})
    await loop.run_forever(stop, env.campaign_poll_seconds)


if __name__ == "__main__":
    asyncio.run(main())

"""Entry point: `python -m voiceai.modules.campaigns.worker` (one replica; scale by running more)."""

from __future__ import annotations

import asyncio
import signal
import uuid
from typing import Any

from voiceai.common.logger import get_logger
from voiceai.core.db import create_db
from voiceai.core.environment import load_environment
from voiceai.core.redis import create_redis_cache
from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.adapters.memory import AllowAll, FakeTrunk
from voiceai.modules.campaigns.adapters.mongo import (
    MongoAttemptStore,
    MongoCampaignStore,
    MongoDailyCounter,
    MongoDncStore,
    MongoIndexes,
    MongoRecipientStore,
)
from voiceai.modules.campaigns.adapters.redis_lease import RedisLeaseStore
from voiceai.modules.campaigns.adapters.system import SystemClock, UuidIds
from voiceai.modules.campaigns.adapters.talko_dial import build_talko_provider
from voiceai.modules.campaigns.adapters.talko_outcomes import build_talko_outcome_source
from voiceai.modules.campaigns.adapters.wallet_billing import build_wallet_billing
from voiceai.modules.campaigns.core.outcomes import OutcomeProcessor
from voiceai.modules.campaigns.core.policy import PackPolicy, load_pack
from voiceai.modules.campaigns.ports import CompliancePolicy, DialProvider
from voiceai.modules.campaigns.worker.capacity import Capacity
from voiceai.modules.campaigns.worker.dialer import Dialer
from voiceai.modules.campaigns.worker.loop import WorkerLoop

logger = get_logger(C.MODULE_NAME)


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
    policy: CompliancePolicy = (
        stub if env.campaign_dial_provider == "fake" else PackPolicy(load_pack(), MongoDncStore(db, indexes))
    )
    trunk: DialProvider = FakeTrunk() if env.campaign_dial_provider == "fake" else build_talko_provider(env)
    billing: Any = stub if env.campaign_dial_provider == "fake" else build_wallet_billing()
    daily = MongoDailyCounter(db, indexes)
    capacity = Capacity(
        attempts,
        env.campaign_partner_max_concurrency,
        env.campaign_line_capacity,
        enforce=env.campaign_dial_provider != "fake",
        daily=daily,
    )
    dialer = Dialer(campaigns, recipients, attempts, trunk, billing, policy, clock, ids, capacity=capacity, daily=daily)
    loop = WorkerLoop(
        f"worker-{uuid.uuid4().hex[:8]}",
        campaigns,
        recipients,
        dialer,
        RedisLeaseStore(redis),
        clock,
        ids,
        env.campaign_claim_batch,
        OutcomeProcessor(attempts, recipients, campaigns, billing, clock),
        outcome_source=None if env.campaign_dial_provider == "fake" else build_talko_outcome_source(),
    )
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    logger.info("campaign worker started", extra={"owner": loop.owner})
    await loop.run_forever(stop, env.campaign_poll_seconds)


if __name__ == "__main__":
    asyncio.run(main())

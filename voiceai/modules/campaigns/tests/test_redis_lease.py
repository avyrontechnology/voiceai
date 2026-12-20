"""RedisLeaseStore against a real Redis (skipped unless CAMPAIGN_TEST_REDIS_URL is set; no Redis in CI sandbox)."""

from __future__ import annotations

import asyncio
import os

import pytest

from voiceai.modules.campaigns.adapters.redis_lease import RedisLeaseStore

URL = os.environ.get("CAMPAIGN_TEST_REDIS_URL")
pytestmark = pytest.mark.skipif(not URL, reason="CAMPAIGN_TEST_REDIS_URL not set")


@pytest.fixture
async def store():
    import redis.asyncio as redis

    client = redis.from_url(URL, decode_responses=True)
    await client.flushdb()
    yield RedisLeaseStore(client)
    await client.aclose()


async def test_exclusive_fenced_renew_and_release(store):
    t1 = await store.acquire("k", "a", 5)
    assert t1 and await store.acquire("k", "b", 5) is None
    assert await store.acquire("k", "a", 5) == t1, "same owner re-confirms the same token"
    assert await store.renew("k", "a", t1, 5) and not await store.renew("k", "b", t1, 5)
    assert not await store.renew("k", "a", t1 + 1, 5)
    await store.release("k", "b", t1)
    assert await store.acquire("k", "b", 5) is None, "non-holder cannot release"
    await store.release("k", "a", t1)
    t2 = await store.acquire("k", "b", 5)
    assert t2 and t2 > t1, "fencing token is monotonic across owners"


async def test_expiry_frees_the_lease(store):
    t1 = await store.acquire("e", "a", 1)
    await asyncio.sleep(1.2)
    t2 = await store.acquire("e", "b", 5)
    assert t2 and t2 > t1
    assert not await store.renew("e", "a", t1, 5), "a stale holder can never renew"

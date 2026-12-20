"""Compliance: timezones/windows, DNC, consent, deferral, and the dial-time guarantees."""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

import pytest

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.adapters.memory import MemoryDncStore
from voiceai.modules.campaigns.core.ingest import parse_chunk
from voiceai.modules.campaigns.core.policy import PackPolicy, is_open, load_pack, narrowed, next_open
from voiceai.modules.campaigns.core.zones import candidate_zones, country_code, resolve_zone, valid_zone
from voiceai.modules.campaigns.models import Campaign, Recipient
from voiceai.modules.campaigns.tests.test_worker import claimer, drain
from voiceai.modules.campaigns.tests.world import World

UTC = timezone.utc
OPEN_UTC = datetime(2026, 1, 5, 5, 0, tzinfo=UTC)  # 10:30 IST
CLOSED_UTC = datetime(2026, 1, 5, 17, 0, tzinfo=UTC)  # 22:30 IST
NINE, TWENTY_ONE = time(9), time(21)


def test_pack_loads_and_validates():
    pack = load_pack()
    assert pack.version == "IN-2026-12" and pack.countries == ["91"]


@pytest.mark.parametrize(
    ("phone", "cc"), [("+919876543210", "91"), ("+14155550123", "1"), ("+971501234567", "971"), ("+999123", None)]
)
def test_country_code_longest_prefix(phone, cc):
    assert country_code(phone) == cc


def test_zone_resolution_order_and_ambiguity():
    assert resolve_zone(None, "+919876543210") == ("Asia/Kolkata", "number")
    assert resolve_zone("Asia/Dubai", "+919876543210") == ("Asia/Dubai", "csv"), "CSV wins"
    assert resolve_zone(None, "+14155550123") == (None, "ambiguous")
    assert resolve_zone(None, "+999123") == (None, "unknown")
    assert len(candidate_zones("+14155550123")) > 3
    assert valid_zone("Asia/Kolkata") and not valid_zone("Mars/Base") and not valid_zone("")


def test_window_ist_half_hour_boundaries_and_closed_cases():
    ist = ("Asia/Kolkata",)
    assert is_open(datetime(2026, 1, 5, 3, 30, tzinfo=UTC), ist, NINE, TWENTY_ONE)  # 09:00 IST
    assert not is_open(datetime(2026, 1, 5, 3, 29, tzinfo=UTC), ist, NINE, TWENTY_ONE)
    assert not is_open(datetime(2026, 1, 5, 15, 30, tzinfo=UTC), ist, NINE, TWENTY_ONE)  # 21:00 IST exactly = closed
    assert not is_open(OPEN_UTC, ist, NINE, NINE), "start == end is closed"
    assert not is_open(OPEN_UTC, (), NINE, TWENTY_ONE), "no known zone never opens"


def test_midnight_crossing_window():
    ist = ("Asia/Kolkata",)
    assert is_open(datetime(2026, 1, 5, 17, 0, tzinfo=UTC), ist, time(21), time(6))  # 22:30 IST
    assert not is_open(OPEN_UTC, ist, time(21), time(6))


def test_multi_zone_needs_every_zone_open():
    ny_la = ("America/New_York", "America/Los_Angeles")
    noon_ny_utc = datetime(2026, 1, 5, 17, 0, tzinfo=UTC)  # 12:00 NY, 09:00 LA
    assert is_open(noon_ny_utc, ny_la, NINE, TWENTY_ONE)
    assert not is_open(noon_ny_utc - timedelta(minutes=1), ny_la, NINE, TWENTY_ONE)  # 08:59 LA


def test_dst_is_respected():
    ny = ("America/New_York",)
    winter, summer = datetime(2026, 1, 5, 14, 0, tzinfo=UTC), datetime(2026, 7, 6, 13, 0, tzinfo=UTC)  # both 09:00 NY
    assert is_open(winter, ny, NINE, TWENTY_ONE) and is_open(summer, ny, NINE, TWENTY_ONE)
    assert not is_open(datetime(2026, 7, 6, 12, 59, tzinfo=UTC), ny, NINE, TWENTY_ONE)


def test_next_open_lands_on_the_opening_minute():
    assert next_open(CLOSED_UTC, ("Asia/Kolkata",), NINE, TWENTY_ONE) == datetime(2026, 1, 6, 3, 30, tzinfo=UTC)
    assert next_open(CLOSED_UTC, ("Asia/Kolkata",), NINE, NINE) is None


def test_campaign_window_can_narrow_but_never_widen():
    pack = load_pack()
    assert narrowed(pack, Campaign(campaign_id="c", window_start="10:00", window_end="18:00")) == (time(10), time(18))
    assert narrowed(pack, Campaign(campaign_id="c", window_start="06:00", window_end="23:00")) == (NINE, TWENTY_ONE)


def rec(phone: str = "+919876543210", **kw) -> Recipient:
    return Recipient(recipient_id="r1", campaign_id="c1", phone_e164=phone, **kw)


async def test_evaluation_order_country_dnc_consent_window():
    dnc = MemoryDncStore()
    policy = PackPolicy(load_pack(), dnc)
    camp = Campaign(campaign_id="c1", tenant_id="t1")
    assert (await policy.evaluate(camp, rec(), OPEN_UTC)).kind == "allow"
    assert (await policy.evaluate(camp, rec("+14155550123"), OPEN_UTC)).reason == C.SKIP_UNSUPPORTED_COUNTRY
    deferred = await policy.evaluate(camp, rec(), CLOSED_UTC)
    assert deferred.kind == "defer" and deferred.until == datetime(2026, 1, 6, 3, 30, tzinfo=UTC)
    await dnc.add("t1", ["+919876543210"], "manual", None)
    assert (await policy.evaluate(camp, rec(), CLOSED_UTC)).kind == "dnc", "DNC beats the window"
    assert not await dnc.contains("t2", "+919876543210"), "DNC is per tenant"


async def test_promotional_needs_consent_others_do_not():
    policy = PackPolicy(load_pack(), MemoryDncStore())
    promo = Campaign(campaign_id="c1", tenant_id="t1", purpose="promotional")
    assert (await policy.evaluate(promo, rec(), OPEN_UTC)).reason == C.SKIP_CONSENT
    assert (await policy.evaluate(promo, rec(consent_source="web"), OPEN_UTC)).reason == C.SKIP_CONSENT
    ok = rec(consent_source="web", consent_at=OPEN_UTC)
    assert (await policy.evaluate(promo, ok, OPEN_UTC)).kind == "allow"
    service = Campaign(campaign_id="c1", tenant_id="t1", purpose="transactional")
    assert (await policy.evaluate(service, rec(), OPEN_UTC)).kind == "allow"


async def test_csv_zone_changes_the_window():
    policy = PackPolicy(load_pack(), MemoryDncStore())
    camp = Campaign(campaign_id="c1", tenant_id="t1")
    dubai = rec(timezone="Asia/Dubai")  # 05:00 UTC = 09:00 Dubai: open
    assert (await policy.evaluate(camp, dubai, OPEN_UTC)).kind == "allow"
    assert (await policy.evaluate(camp, dubai, OPEN_UTC - timedelta(minutes=1))).kind == "defer"


def test_csv_columns_become_meta_and_bad_values_are_row_errors():
    text = "phone,timezone,consent_source,consent_at,name\n9876543210,Asia/Dubai,web,2026-01-01T10:00:00,Asha\n9876543211,Mars/Base,,,B\n9876543212,,web,notadate,C\n"
    out = parse_chunk(text, None, 0, final=True)
    assert out.rows == [
        (
            "+919876543210",
            {"name": "Asha"},
            {"timezone": "Asia/Dubai", "consent_source": "web", "consent_at": "2026-01-01T10:00:00"},
        )
    ]
    assert out.errors == [(3, "invalid timezone"), (4, "invalid consent_at")]


async def test_dnc_added_mid_run_is_never_dialed():
    w = World(recipients=10)
    w.clock = type(w.clock)(OPEN_UTC)
    w.leases._clock = w.clock
    await w.seed()
    dnc = MemoryDncStore()
    blocked = {r.phone_e164 for r in list(w.recipients.rows.values())[:4]}
    d = w.dialer()
    d.compliance = PackPolicy(load_pack(), dnc)
    token, rows = await claimer(w).claim("c1", 4, 3)
    for r in rows:
        await d.run_one(r, token)
    await dnc.add("t1", sorted(blocked), "manual", None)  # added while the campaign is running
    await drain(w, claimer(w), d)
    dialed_phones = {w.recipients.rows[a.recipient_id].phone_e164 for a in w.attempts.rows.values()}
    late = {p for p in blocked if p not in {w.recipients.rows[r.recipient_id].phone_e164 for r in rows}}
    assert not (late & dialed_phones), "a number listed after the claim is never dialed"
    statuses = {w.recipients.rows[r].status for r in w.recipients.rows if w.recipients.rows[r].phone_e164 in late}
    assert statuses == {C.RecipientStatus.DNC}
    assert all(
        w.recipients.rows[r].skip_reason == C.SKIP_DNC
        for r in w.recipients.rows
        if w.recipients.rows[r].phone_e164 in late
    )


async def test_closed_window_defers_without_dropping_then_dials_once_open():
    w = World(recipients=5)
    w.clock = type(w.clock)(CLOSED_UTC)
    w.leases._clock = w.clock
    await w.seed()
    d = w.dialer()
    d.compliance = PackPolicy(load_pack(), MemoryDncStore())
    await drain(w, claimer(w), d)
    assert not w.trunk.calls and (await w.recipients.count_by_status("c1")) == {C.RecipientStatus.PENDING: 5}
    w.clock.advance(10 * 3600)  # 03:00 UTC = 08:30 IST: still closed
    await drain(w, claimer(w), d)
    assert not w.trunk.calls
    w.clock.advance(31 * 60)
    await drain(w, claimer(w), d)
    assert len(w.trunk.calls) == 5 == len(set(w.trunk.calls))

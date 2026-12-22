# 0104 — Daily call limit for a campaign

## Why
A campaign dials as fast as its concurrency allows until the list is done. Customers want a ceiling on calls per day (budget, agent availability, carrier etiquette) without stopping and restarting the campaign by hand.

## Behaviour
- `daily_call_cap` (optional, 1 to 100000) and `cap_timezone` (IANA name, default `Asia/Kolkata`; unknown name is a 422) are set when the campaign is created and copied by "retry failed". No edit route exists, so they cannot change while running.
- The day is the calendar day in `cap_timezone`; a new day starts at that zone's midnight (daylight saving follows the zone).
- Every call is counted atomically before it is placed (one conditional increment per campaign per day: two workers cannot both take the last slot). Retries count as calls; the cap is calls, not money.
- A call that is provably not placed hands its slot back: no free line, lost claim race, carrier refusal. A call whose result is unknown stays counted (it may have been placed).
- When today is full the recipient goes back to pending, queued for the next local midnight, with no attempt consumed. The campaign stays running and resumes by itself.
- Allocation offers a campaign no more than what is left today, so a used-up campaign claims nothing instead of leasing and parking recipients one by one. The atomic count remains the real guarantee.
- The campaign view carries `daily_calls_today` (null when there is no limit). Campaigns without a limit are never counted and behave exactly as before.

## Data
New collection `campaign_daily_counts`: one row `{campaign_id, day, count}` per campaign per day, unique index on `(campaign_id, day)`. Additive; nothing existing is rewritten. Old rows are small and may be kept.

## Tests
Day boundary and DST, naive time, unknown zone; request validation; API round trip; stop at limit; no limit not counted; reset next day; refusal returns slot, unknown keeps it; no-line does not use a slot; concurrent race; loop claims nothing when full then resumes; allocation arithmetic; both counters; retry copy.

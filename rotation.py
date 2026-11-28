"""Which account serves a request, and what happens when it fails.

This is the part of the account pool that decides where money is spent, so it is
separated from `pool.py` (which owns the settings and the batch actions) and kept
free of the HTTP layer.

## The two modes, and why the switch is about delegation only

* **pool off** — the account the user picked is the one that serves, and a failure
  is reported as it happened. No rotation. The user asked for manual control.
* **pool on** — every request starts at the front of `pool.rank()`, and a failure
  that another account could survive moves to the next usable member.

The switch never gates the manual actions: check-in and probe still work with the
pool off. Those are things the user asked for, not things the plugin decided.

## Which failures rotate, and which do not

The question is only "could another account answer this", never "what exactly went
wrong" (that is `shim.describe_failure`'s job):

* **429 / 402 / 401 / 403 / 502 / 5xx** — the account's own state. Another account
  very likely succeeds, so rotate.
* **400 / 404 / 422** — the request itself. Every account answers the same, so
  retrying only makes the user wait longer for the identical error.
* **11128 (channel reject)** — this is about the request's fingerprint, not the
  account. Rotating burns another account's quota to be told the same thing.
* **14003 / queue codes** — about the model, not the account. Upstream's own advice
  is to switch models.
* **a stream that already sent bytes** — never retried. The bytes are out; replaying
  would hand the client two spliced answers.

## What is recorded, and what is not

A failure that says something about the ACCOUNT is written as that account's
measurement (with the reset time the upstream body stated, if any), so the next
request starts from a usable account instead of hitting the same limiter again.

HTTP 400 is deliberately not recorded: it is about the request, and benching a
healthy account over it idles an account that did nothing wrong. Accounts that are
not ticked into the pool are not recorded either — ticking is the consent to spend
that account's credits, and a measurement is a spending decision.
"""

from __future__ import annotations

import time
from typing import Any

import pool

#: Pause before retrying on another account. Upstream uses 2000 ms: an immediate
#: retry on a companion account tends to hit the same volume limiter, because the
#: limit is per-IP as well as per-credential.
ACCOUNT_GAP_SECONDS = 2.0

#: Kinds where another account cannot help, so rotating only spends a round trip.
NOT_WORTH_ROTATING = frozenset({"client", "model_busy", "channel_reject", "model_queue"})

#: Statuses that are the ACCOUNT's state rather than the request's.
ACCOUNT_STATUSES = frozenset({401, 402, 403, 429})

#: Upstream's "account restricted" code. It names the account, so rotating is the
#: right response — the opposite of 11128, which names the request.
CODE_ACCOUNT_RESTRICTED = 11140


def should_rotate(status: int | None, text: str = "", kind: str | None = None) -> bool:
    """Whether trying another account could change this answer.

    ``status`` may be None for a transport failure, which is worth rotating: the
    upstream was never reached, so the next account is a genuinely different try.

    ``kind`` is `shim.failover_kind`'s classification, when the caller has it. It is
    authoritative where present, because some failures carry a status that reads
    like the account's while the code inside names something else entirely — 14003
    arrives as a 429 but belongs to the model, and 11128 arrives as a 400 but belongs
    to the request's fingerprint. Passing the classification keeps this module from
    re-deriving an answer the caller already computed.
    """
    if kind is not None:
        if kind in NOT_WORTH_ROTATING:
            return False
        if kind == "account":
            return True
    body = (text or "").lower()
    # A specific code beats the status, because these arrive wearing a status that
    # would otherwise be classified the wrong way: 11128 is a 400 but is about the
    # request, 14003 arrives as a 429 but is about the model.
    if str(CODE_ACCOUNT_RESTRICTED) in body:
        return True
    if "11128" in body:
        return False
    if "14003" in body:
        return False
    if status is None:
        return True
    if status in ACCOUNT_STATUSES:
        return True
    if status >= 500:
        return True
    return False


def _epoch_of(value: Any) -> float | None:
    """An ISO-8601 stamp (what the upstream body states) or epoch to epoch seconds.

    `upstream.parse_reset_time` deliberately answers ISO text, because it honours the
    offset the body declares; `pool` stores epoch seconds. Converting here keeps both
    sides honest instead of making the caller guess which form to hand over.
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if value > 0 else None
    text = str(value or "").strip()
    if not text:
        return None
    import datetime as _dt

    try:
        return _dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def record_failure(account_id: str, *, status: int | None, text: str = "",
                   retry_at: Any = None, transport: bool = False,
                   region: Any = None) -> None:
    """Write this failure as the account's measurement. Never raises.

    Bookkeeping must never turn a request failure into a different failure, so
    every path here is guarded. A transport failure is recorded with its flag set:
    `pool._is_limited` reads that flag and declines to bench the account, because a
    network blip says nothing about whether the account is usable.
    """
    if not account_id:
        return
    try:
        if not transport and not should_rotate(status, text):
            # The request was bad, not the account. Recording it would idle a
            # healthy account for the whole cooldown over a mistake in the body.
            return
        pool.record_probe(account_id, {
            "ok": False,
            "reason": (text or "")[:200],
            "retry_at": _epoch_of(retry_at),
            "transport": bool(transport),
            "status": status,
        }, source="request", region=region)
    except Exception:  # noqa: BLE001 - never let bookkeeping fail a request
        return


def candidates(region: Any = None) -> list[dict[str, Any]]:
    """The pool's members for one region, in serving order, usable ones only.

    Members only: an account that is not ticked is not a spending candidate, no
    matter how good its balance looks. An empty member list answers empty — it must
    never degrade into "then use every account", which is the one interpretation
    that spends credits the user never authorised.
    """
    settings = pool.state(region)
    members = list(settings.get("members") or [])
    if not members:
        return []
    try:
        rows = pool.visible_accounts_for(region).get("accounts") or []
    except Exception:  # noqa: BLE001 - an unreadable store has no candidates
        return []
    wanted = set(members)
    mine = [row for row in rows if str(row.get("id") or "") in wanted]
    # Annotate with the credit reading so the ranking can use it, exactly as the
    # card's summary does — otherwise routing and display would rank differently.
    # `region` on BOTH calls: `rank` sorts by one region's cooldown ledger, so a
    # filter reading the default region's ledger would keep an account that the very
    # ordering just demoted — the pool would serve a benched account and the bench
    # would look like it never worked.
    ranked = pool.rank(mine, region)
    return [row for row in ranked if not pool._is_limited(row, region)]  # noqa: SLF001 - same package


def order(region: Any = None) -> list[str]:
    """Account ids in serving order, usable ones only. The pool's public answer."""
    return [str(row.get("id") or "") for row in candidates(region)]


def serving_account(region: Any = None) -> str:
    """Who serves the next request, by the pool's own rules.

    With the pool off this is the account the user picked, which may be empty (the
    caller then falls back to its own default). With the pool on it is the front of
    the ranked list, and an empty answer means every member is benched — the caller
    must then use the saved choice rather than invent one, so the user sees the
    upstream's own error instead of a silent switch.
    """
    settings = pool.state(region)
    if not settings.get("enabled"):
        return str(settings.get("selected") or "")
    ranked = order(region)
    return ranked[0] if ranked else ""


def plan(region: Any = None, *, exclude: list[str] | None = None) -> list[str]:
    """The rotation order for one request: everyone usable, minus those already tried.

    Returned as ids rather than credentials so the caller owns token lookup and this
    module stays free of the credential store.
    """
    skip = {str(item) for item in (exclude or []) if item}
    return [account_id for account_id in order(region) if account_id not in skip]


def describe_attempts(tried: list[str], names: dict[str, str] | None = None) -> str:
    """The sentence appended to a final error: how many accounts were tried.

    Stated in the error on purpose. A user who turned the pool on and still sees a
    429 needs to know whether rotation ran out of accounts or never happened — the
    two call for different fixes (add an account vs. look at the request).
    """
    count = len([item for item in tried if item])
    if count == 0:
        return ""
    if count == 1:
        return "已尝试 1 个账号"
    labels = names or {}
    tail = "、".join(labels.get(item, item)[:24] for item in tried[:3] if item)
    more = f" 等 {count} 个" if count > 3 else ""
    return f"已尝试 {count} 个账号（{tail}{more}）"


def sleep_between() -> None:
    """Wait before trying the next account. Skipped when it would be pointless."""
    time.sleep(ACCOUNT_GAP_SECONDS)

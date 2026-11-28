"""Per-claim verification of README.en.md against this build.

Every line prints PASS/FAIL with the measured value. Not a test suite — a report
whose numbers can be read back and argued with.

Field names matter here: the roster speaks `context` / `max_output`, the pool
speaks `live_remaining` / `package_rows` / `rate_limited`. An earlier draft of
this script invented its own names and reported 7 failures that were all the
script's own fault — the first run printed wrong numbers confidently. Check a
field against the code before treating a FAIL as a defect.
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, r"C:\Users\daiwe\Downloads\Hermes-connect-workbuddy")

import model_settings
import native_modality
import pool
import shim
import upstream

FAILS: list[str] = []


def claim(text: str, ok: object, detail: str = "") -> None:
    ok = bool(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {text}")
    if detail:
        for line in detail.splitlines():
            print(f"        {line}")
    if not ok:
        FAILS.append(text)


print("=" * 78)
print("README.en.md  ->  Hermes build, measured")
print("=" * 78)

# ---------------------------------------------------------------- catalogue
data = upstream.config_document(refresh=True)
claim("catalog reads /v3/config", data.get("ok") is True, f"host={data.get('host')}")

doc = data["data"]
cli_ids = upstream._cli_roster_ids(doc)
offered = [i for i in cli_ids if not upstream._is_router_slot(i)]
claim("roster = agents[cli].models minus routers",
      len(cli_ids) == 17 and len(offered) == 16 and "auto" in cli_ids,
      f"cli={len(cli_ids)} offered={len(offered)}")

roster = upstream.roster(region="cn")
rows = roster["models"]
claim("roster() agrees with agents[cli], in order",
      [r["id"] for r in rows] == offered, f"roster={len(rows)}")
claim("no router id reaches the picker",
      not any(upstream._is_router_slot(r["id"]) for r in rows))
claim("roster count() is the picker count", roster.get("count") == len(rows),
      f"count={roster.get('count')}")

zero = [r["id"] for r in rows if not r.get("context") or not r.get("max_output")]
claim("every offered row declares both windows", not zero, f"zero-window: {zero}")

# -------------------------------------------------------------------- vision
summary = model_settings.summary(region="cn")
checked = sorted(mid for mid, row in summary["models"].items() if row.get("vision"))
on_roster = sorted(m for m in offered
                   if native_modality.native_modality_of(m) == "multimodal")
claim("vision pre-checks exactly the roster's native-multimodal models",
      checked == on_roster, f"checked={checked}\nexpected={on_roster}")
claim("text-only and unverified ids stay unchecked",
      all(summary["models"][m].get("vision") is False
          for m in offered if native_modality.native_modality_of(m) != "multimodal"),
      f"multimodal on roster={len(on_roster)}/{len(offered)}")

# -------------------------------------------------------------- disabled rows
raw = {str(r.get("id")): r for r in (doc.get("models") or []) if isinstance(r, dict)}
disabled = sorted(i for i, r in raw.items() if r.get("disabled") is True)
claim("no disabled row reaches the picker",
      not (set(disabled) & {r["id"] for r in rows}), f"disabled upstream: {disabled}")

# ------------------------------------------------------------------- regions
claim("CN and global read different hosts",
      upstream._config_hosts("cn") != upstream._config_hosts("global"),
      f"cn={upstream._config_hosts('cn')}\nglobal={upstream._config_hosts('global')}")
claim("global host is NOT the CN host set",
      not set(upstream._config_hosts("global")) & set(upstream.CONFIG_HOSTS))
claim("CN legacy fallback registered", callable(getattr(upstream, "_legacy_cn_models", None)))

# --------------------------------------------------------------- off-thinking
refuses = shim.REFUSES_OFF_MODEL_IDS
claim("the 9 'refuses off' ids are pinned", len(refuses) == 9, f"{sorted(refuses)}")
claim("a refused id can never be handed the off tier",
      all(model_settings._allow_off(m, {"allow_off": True}) is False for m in refuses))

# ---------------------------------------------------------------------- pool
now = time.time()


def acct(ident: str, credits: float, packs=None, **kw):
    row = {"id": ident, "uin": ident, "live_remaining": credits, "credits_read_at": now}
    if packs:
        row["package_rows"] = packs
    row.update(kw)
    return row


order = [r["id"] for r in pool.rank([
    acct("ccc", 9000.0, rate_limited=True),          # unusable, biggest balance
    acct("aaa", 500.0),                              # plain
    acct("bbb", 100.0, [{"remaining": 5.0, "expires_at": now + 86400}]),  # lapsing
], region="cn")]
claim("expiring credits outrank a larger balance", order.index("bbb") < order.index("aaa"), f"{order}")
claim("an unusable account sorts last", order[-1] == "ccc", f"{order}")

tiny = [r["id"] for r in pool.rank([
    acct("big", 50000.0),
    acct("tiny", 1.0, [{"remaining": 1.0, "expires_at": now + 3600}]),
], region="cn")]
claim("1 expiring credit outranks 50,000 safe ones", tiny[0] == "tiny", f"{tiny}")

# ------------------------------------------------------------------ thinking
signed = {"role": "assistant", "content": [
    {"type": "thinking", "thinking": "x", "signature": "s"}, {"type": "text", "text": "ok"}]}
unsigned = {"role": "assistant", "content": [
    {"type": "thinking", "thinking": "x"}, {"type": "text", "text": "ok"}]}
body = {"messages": [{"role": "user", "content": "q"}, unsigned, signed,
                     {"role": "user", "content": "r"}]}
changed = shim.strip_historical_thinking(body)
claim("foreign (unsigned) thinking dropped, own (signed) kept",
      changed == 1 and len(body["messages"][2]["content"]) == 2
      and len(body["messages"][1]["content"]) == 1, f"changed={changed}")

print("\n" + "=" * 78)
print(f"FAILED: {len(FAILS)}" if FAILS else "ALL CLAIMS PASS")
for f in FAILS:
    print(f"  - {f}")
print("=" * 78)

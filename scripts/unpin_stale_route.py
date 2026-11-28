"""Unpin Hermes sessions whose saved route points at a dead local endpoint.

The problem this solves
-----------------------
``persistence/gateway/routing.py::gateway_runtime`` lets a *nested*
``model_config.gateway_runtime`` object that carries a truthy ``provider`` win
whole over the ambient ``config.yaml`` route. A session that took a turn while
this plugin still pointed at the bridge (port 8790) therefore keeps dialling
8790 forever: editing ``config.yaml`` and restarting the gateway changes
nothing, and every turn fails with ``HTTP 500: Internal Server Error`` while
the shim on 8791 is perfectly healthy.

A second holder is ``gateway_routing.entry_json -> model_override``, written by
``/model``. Both are audited here.

What "repair" means
-------------------
Drop the stale nested route and the billing endpoint columns that name the dead
host. The route then projects as empty, so ``resume_route`` falls back to the
ambient ``config.yaml`` route — which the bundled provider plugin has already
repointed at the shim.

Usage
-----
    python scripts/unpin_stale_route.py                          # report only
    python scripts/unpin_stale_route.py --dead-ports 8787,8790   # several ports
    python scripts/unpin_stale_route.py --dead-ports 8787,8790 --apply --i-have-a-backup

Run it with the interpreter that owns Hermes' environment. **Backing up
``state.db`` by copying the file is not enough**: Hermes runs SQLite in WAL
mode, so committed state lives partly in ``state.db-wal`` and a plain copy
captures a stale snapshot. Use SQLite's backup API (or ``VACUUM INTO``), and
``pragma wal_checkpoint(TRUNCATE)`` afterwards so the repair cannot be lost to a
restart.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

DEFAULT_PORT = 8790

#: where a dead port should be repointed. The shim owns the request path and is
#: what the bundled provider plugin already advertises, so every dead loopback
#: endpoint collapses onto it.
LIVE_SHIM = "127.0.0.1:8791"
LIVING_FOR: dict[str, str] = {}


def hermes_home() -> Path:
    env = os.environ.get("HERMES_HOME", "").strip()
    if env:
        return Path(env)
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        candidate = Path(local) / "hermes"
        if candidate.is_dir():
            return candidate
    return Path.home() / ".hermes"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="write the repair (default: report only)")
    parser.add_argument(
        "--port", type=int, action="append", default=None,
        help=f"a dead port to unpin; repeatable (default {DEFAULT_PORT}, or --dead-ports)",
    )
    parser.add_argument(
        "--dead-ports", default="",
        help="comma-separated ports to unpin, e.g. 8787,8790",
    )
    parser.add_argument("--db", default="", help="explicit path to state.db")
    parser.add_argument(
        "--use-workbuddy", default="",
        help="provider entry id to route sessions to, e.g. the WorkBuddy UUID in providers:",
    )
    parser.add_argument(
        "--model", default="deepseek-v4-flash",
        help="model id for --use-workbuddy (default deepseek-v4-flash)",
    )
    parser.add_argument(
        "--i-have-a-backup",
        action="store_true",
        help="required with --apply: confirms state.db was copied somewhere safe",
    )
    args = parser.parse_args(argv)
    ports: list[int] = list(args.port or [])
    if args.dead_ports:
        ports += [int(p) for p in args.dead_ports.split(",") if p.strip()]
    if not ports:
        ports = [DEFAULT_PORT]
    seen: list[int] = []
    for port in ports:
        if port not in seen:
            seen.append(port)
    args.ports = seen
    return args


def repair_sessions(con: sqlite3.Connection, needle: str) -> list[tuple[str, str]]:
    """Return ``(session_id, new_model_config_json)`` for every stale session row.

    A row is stale only when it actually *names* ``needle``. The bare
    ``provider: custom`` bucket is cleared as a consequence of removing a stale
    route, never as a trigger on its own — otherwise every session that ever ran
    on a loopback endpoint would be reported as broken.
    """
    repairs: list[tuple[str, str]] = []
    rows = con.execute("select id, model_config, billing_base_url from sessions").fetchall()
    for sid, raw, billing_url in rows:
        try:
            config = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except (TypeError, ValueError):
            continue
        if not isinstance(config, dict):
            continue
        changed = False
        nested = config.get("gateway_runtime")
        if isinstance(nested, dict) and needle in str(nested.get("base_url") or ""):
            del config["gateway_runtime"]
            changed = True
        for key in ("base_url", "api_mode"):
            if needle in str(config.get(key) or ""):
                del config[key]
                changed = True
        if changed and str(config.get("provider") or "") == "custom":
            # a bare ``custom`` bucket with no endpoint left is what a dead
            # loopback route leaves behind; drop it so resolution is ambient.
            del config["provider"]
        if needle in str(billing_url or ""):
            # the billing columns are the served-route record; clear them or
            # ``gateway_runtime`` would resurrect ``provider=custom`` from them.
            changed = True
        if changed:
            repairs.append((sid, json.dumps(config, ensure_ascii=False)))
    return repairs


def select_workbuddy(con: sqlite3.Connection, provider_id: str, model: str) -> list[tuple[str, str]]:
    """Point a frozen policy's ``model`` block back at the WorkBuddy provider entry.

    A session that was ever switched with ``/model`` keeps that pick frozen: its
    ``model.provider`` reads ``custom:deepseek`` and its ``base_url``
    ``https://api.deepseek.com``. The session works, but it bills the official
    API instead of the loopback shim. Repointing the dead port alone does not
    undo that — the *provider* is the route, not the URL.
    """
    found: list[tuple[str, str]] = []
    rows = con.execute(
        "select key, value from state_meta where key like 'gateway.local_policy.v1:%'"
    ).fetchall()
    for key, value in rows:
        try:
            record = json.loads(value)
        except (TypeError, ValueError):
            continue
        policy = record.get("policy") if isinstance(record, dict) else None
        if not isinstance(policy, dict):
            continue
        raw = policy.get("config_json")
        if not isinstance(raw, str):
            continue
        try:
            config = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(config, dict):
            continue
        providers = config.get("providers")
        if not isinstance(providers, dict) or provider_id not in providers:
            continue
        model_block = config.get("model")
        if not isinstance(model_block, dict):
            continue
        entry = providers.get(provider_id) or {}
        entry_api = str(entry.get("api") or "")
        already = (
            str(model_block.get("provider")) == provider_id
            and str(model_block.get("base_url")) == entry_api
            and str(model_block.get("default")) == model
        )
        if already:
            continue
        model_block["default"] = model
        model_block["provider"] = provider_id
        model_block["base_url"] = entry_api
        model_block.setdefault("api_mode", "chat_completions")
        # a pick baked into the frozen block would re-select the old entry
        model_block.pop("selection_profile", None)
        policy["model"] = model
        policy["config_json"] = json.dumps(config, ensure_ascii=False)
        found.append((key, json.dumps(record, ensure_ascii=False)))
    return found


def find_stale_policies(con: sqlite3.Connection, needle: str) -> list[tuple[str, str]]:
    """Return ``(state_meta_key, new_value_json)`` for frozen session policies naming a dead port.

    This is the one that actually matters. A gateway session runs on its *frozen*
    launch policy — ``gateway.local_policy.v1:<session>`` holds a full copy of the
    profile config under ``policy.config_json``. ``route_runtime`` reads that copy,
    never the live ``config.yaml``, so editing the config (or clearing the session
    row) changes nothing: the frozen endpoint keeps winning. Only patching the
    frozen copy, or dropping the policy so it is rebuilt, moves the session.
    """
    found: list[tuple[str, str]] = []
    rows = con.execute(
        "select key, value from state_meta where key like 'gateway.local_policy.v1:%'"
    ).fetchall()
    for key, value in rows:
        try:
            record = json.loads(value)
        except (TypeError, ValueError):
            continue
        policy = record.get("policy") if isinstance(record, dict) else None
        if not isinstance(policy, dict):
            continue
        raw = policy.get("config_json")
        if not isinstance(raw, str) or needle not in raw:
            continue
        try:
            config = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(config, dict):
            continue
        model_block = config.get("model")
        if isinstance(model_block, dict):
            # repoint at the living endpoint rather than dropping the key: the
            # policy is the session's identity, and an empty route would simply
            # re-freeze whatever config.yaml says on the next rebuild.
            if needle in str(model_block.get("base_url") or ""):
                model_block["base_url"] = model_block["base_url"].replace(
                    needle, LIVING_FOR.get(needle, LIVE_SHIM)
                )
        # ``model.base_url`` is not the only endpoint in the frozen tree: a
        # named provider under ``providers:`` / ``custom_providers:`` carries its
        # own ``api`` / ``base_url``, and *that* is what the resolver dials when
        # ``model.provider`` names the entry. Miss it and the session keeps
        # failing even though ``model.base_url`` looks right.
        _repoint_endpoints(config, needle)
        policy["config_json"] = json.dumps(config, ensure_ascii=False)
        found.append((key, json.dumps(record, ensure_ascii=False)))
    return found


def _repoint_endpoints(config: dict, needle: str) -> int:
    """Rewrite every ``api``/``base_url`` in the tree that names *needle*; return the count."""
    replacement = LIVING_FOR.get(needle, LIVE_SHIM)
    touched = 0

    def walk(node: object) -> None:
        nonlocal touched
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("api", "base_url") and isinstance(value, str) and needle in value:
                    node[key] = value.replace(needle, replacement)
                    touched += 1
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(config)
    return touched


def find_stale_overrides(con: sqlite3.Connection, needle: str) -> list[tuple[str, str, str]]:
    """Return ``(scope, session_key, new_entry_json)`` for stale ``/model`` overrides.

    Pure: it only reads, so a report run never leaves a pending write behind.
    """
    found: list[tuple[str, str, str]] = []
    rows = con.execute("select scope, session_key, entry_json from gateway_routing").fetchall()
    for scope, skey, entry in rows:
        try:
            data = json.loads(entry)
        except (TypeError, ValueError):
            continue
        override = data.get("model_override") if isinstance(data, dict) else None
        if not isinstance(override, dict):
            continue
        if needle not in json.dumps(override, ensure_ascii=False):
            continue
        for key in ("base_url", "provider"):
            override.pop(key, None)
        data["model_override"] = {k: v for k, v in override.items() if v not in (None, "")} or None
        found.append((scope, skey, json.dumps(data, ensure_ascii=False)))
    return found


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    db = Path(args.db) if args.db else hermes_home() / "state.db"
    if not db.is_file():
        print(f"state.db not found: {db}", file=sys.stderr)
        return 2
    needles = [f"127.0.0.1:{port}" for port in args.ports]

    con = sqlite3.connect(str(db), timeout=30)
    con.execute("pragma busy_timeout=30000")

    reselected: list[tuple[str, str]] = []
    if args.use_workbuddy:
        reselected = select_workbuddy(con, args.use_workbuddy, args.model)
        print(f"database  : {db}")
        print(f"route to  : {args.use_workbuddy} / {args.model}")
        print(f"policies to reselect: {len(reselected)}")
        for key, _ in reselected:
            print(f"  - {key.split(':')[-1]}")
        if not reselected:
            print("\nnothing to do")
            con.close()
            return 0
        if not args.apply:
            print("\n(dry run; re-run with --apply --i-have-a-backup to write)")
            con.close()
            return 0
        if not args.i_have_a_backup:
            print("\nrefusing to write without --i-have-a-backup", file=sys.stderr)
            con.close()
            return 2
        with con:
            for key, payload in reselected:
                con.execute("update state_meta set value=? where key=?", (payload, key))
        print(f"\nreselected {len(reselected)} frozen policies -> {args.use_workbuddy}")
        con.close()
        return 0

    sessions: list[tuple[str, str]] = []
    overrides: list[tuple[str, str, str]] = []
    policies: list[tuple[str, str]] = []
    per_port: dict[str, tuple[int, int, int]] = {}
    for needle in needles:
        found_sessions = repair_sessions(con, needle)
        found_overrides = find_stale_overrides(con, needle)
        found_policies = find_stale_policies(con, needle)
        per_port[needle] = (len(found_sessions), len(found_overrides), len(found_policies))
        sessions += found_sessions
        overrides += found_overrides
        policies += found_policies
    # a row can name more than one dead endpoint; write it once
    sessions = list({sid: payload for sid, payload in sessions}.items())
    overrides = list({(sc, sk): payload for sc, sk, payload in overrides}.items())
    overrides = [(sc, sk, payload) for (sc, sk), payload in overrides]
    policies = list({key: payload for key, payload in policies}.items())

    print(f"database  : {db}")
    for needle, (ns, no, npol) in per_port.items():
        print(f"unpinning : {needle}  (sessions={ns}, overrides={no}, frozen_policies={npol})")
    print(f"\nsessions needing repair   : {len(sessions)}")
    for sid, _ in sessions:
        print(f"  - {sid}")
    print(f"overrides needing repair  : {len(overrides)}")
    print(f"frozen policies to repoint: {len(policies)}")
    for key, _ in policies:
        print(f"  - {key.split(':')[-1]}")

    if not sessions and not overrides and not policies:
        print("\nnothing to do")
        con.close()
        return 0
    if not args.apply:
        print("\n(dry run; re-run with --apply --i-have-a-backup to write)")
        con.close()
        return 0
    if not args.i_have_a_backup:
        print("\nrefusing to write without --i-have-a-backup", file=sys.stderr)
        con.close()
        return 2

    with con:
        for sid, payload in sessions:
            con.execute(
                "update sessions set model_config=?, billing_base_url=NULL, billing_provider=NULL where id=?",
                (payload, sid),
            )
        for key, payload in policies:
            con.execute("update state_meta set value=? where key=?", (payload, key))
        for scope, skey, payload in overrides:
            con.execute(
                "update gateway_routing set entry_json=? where scope=? and session_key=?",
                (payload, scope, skey),
            )

    left_sessions = 0
    left_routing = 0
    left_policies = 0
    for needle in needles:
        left_sessions += con.execute(
            "select count(*) from sessions where model_config like ? or ifnull(billing_base_url,'') like ?",
            (f"%{needle}%", f"%{needle}%"),
        ).fetchone()[0]
        left_routing += con.execute(
            "select count(*) from gateway_routing where entry_json like ?", (f"%{needle}%",)
        ).fetchone()[0]
        left_policies += con.execute(
            "select count(*) from state_meta where key like 'gateway.local_policy.v1:%' and value like ?",
            (f"%{needle}%",),
        ).fetchone()[0]
    con.close()

    print(
        f"\nrepaired {len(sessions)} sessions, {len(overrides)} overrides, "
        f"{len(policies)} frozen policies"
    )
    print(f"residue: sessions={left_sessions} routing={left_routing} policies={left_policies}")
    return 0 if left_sessions == 0 and left_routing == 0 and left_policies == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

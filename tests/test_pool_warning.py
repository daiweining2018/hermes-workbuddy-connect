"""The pool warning must distinguish "nobody picked" from "everybody benched".

These are different problems with different fixes, and merging them into one
"unavailable" sends the user to the wrong screen. The live install happens to be in
the first state right now (pool on, no members), which is what surfaced the need.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'dashboard'))
import pool  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def test_no_warning_when_the_pool_is_off() -> None:
    settings = {"enabled": False, "members": []}
    check("off means no warning", pool._pool_warning(settings, []) is None)


def test_no_candidate_when_on_without_members() -> None:
    settings = {"enabled": True, "members": []}
    warning = pool._pool_warning(settings, [{"id": "a"}])
    check("warning present", isinstance(warning, dict), str(warning))
    check("kind is no-candidate", warning.get("kind") == "no-candidate", str(warning))
    check("message is actionable", "勾选" in warning.get("message", ""), warning.get("message", ""))


def test_all_busy_when_every_member_is_excluded() -> None:
    settings = {"enabled": True, "members": ["a", "b"]}
    rows = [{"id": "a", "excludedBy": "rate-limited"},
            {"id": "b", "excludedBy": "model-busy"}]
    warning = pool._pool_warning(settings, rows)
    check("warning present", isinstance(warning, dict), str(warning))
    check("kind is all-busy", warning.get("kind") == "all-busy", str(warning))
    check("counts the members", warning.get("members") == 2, str(warning))


def test_no_warning_when_someone_is_usable() -> None:
    settings = {"enabled": True, "members": ["a", "b"]}
    rows = [{"id": "a", "excludedBy": "rate-limited"}, {"id": "b"}]
    check("no warning", pool._pool_warning(settings, rows) is None)
    # A member excluded but a NON-member free must still warn: only members count.
    rows2 = [{"id": "a", "excludedBy": "rate-limited"}, {"id": "c"}]
    warning = pool._pool_warning({"enabled": True, "members": ["a"]}, rows2)
    check("non-members do not satisfy the pool", warning is not None
          and warning.get("kind") == "all-busy", str(warning))


def test_a_hidden_account_is_reported_by_name(monkeypatch) -> None:
    """The hidden list must not be built by filtering the VISIBLE rows.

    A hidden account is invisible precisely because it was removed from `rows`, so
    filtering `rows` for hidden ids can only ever return nothing. That is why 「已隐藏」
    read 0 immediately after a successful hide: the 删除 button worked, and the panel
    said it hadn't. The name has to come from the credential store instead.
    """
    import credentials

    # Stubbed, not the live store: a test that reads real accounts breaks the moment the
    # user signs out of one, and says nothing about the logic under test.
    monkeypatch.setattr(credentials, "load",
                        lambda: [{"id": "h1", "nickname": "hidden-test-account"},
                                 {"id": "v1", "nickname": "visible"}])
    rows = pool._hidden_account_rows(["h1"])
    check("hidden row is listed", len(rows) == 1, str(rows))
    check("name resolved from the store", rows[0]["name"] == "hidden-test-account", str(rows))
    check("empty in, empty out", pool._hidden_account_rows([]) == [], "[]")


def test_a_hidden_id_with_no_stored_name_is_still_listed(monkeypatch) -> None:
    """Losing the label is acceptable; losing the row is not — it is the way back.

    If the credential store cannot name a hidden id (sign-out race, hand-edited file),
    the id itself stands in. Dropping the row would strand the account: still hidden,
    with no control left to unhide it.
    """
    import credentials

    monkeypatch.setattr(credentials, "load", lambda: [])
    rows = pool._hidden_account_rows(["orphan"])
    check("orphan still listed", len(rows) == 1, str(rows))
    check("id used as the name", rows[0]["name"] == "orphan", str(rows))


def test_ghost_members_are_listed_not_dropped() -> None:
    rows = [{"id": "a"}]
    ghosts = pool._ghost_members(rows, ["a", "gone-1", "gone-2"])
    check("two ghosts", len(ghosts) == 2, str(ghosts))
    check("ghost keeps its id", {g["id"] for g in ghosts} == {"gone-1", "gone-2"}, str(ghosts))
    check("known member excluded", all(g["id"] != "a" for g in ghosts), str(ghosts))


def test_an_empty_account_list_reports_no_ghosts() -> None:
    """A read failure must not be reported as "all your members are broken".

    An empty `rows` makes every member a non-match, so the whole pool rendered as
    「失效成员」 — a full batch of false positives produced by a failed or not-yet-finished
    account read, at the moment the user is least able to tell it apart from the truth.
    Silence is the honest answer here: we do not know, so we do not accuse.
    """
    check("empty rows -> no ghosts", pool._ghost_members([], ["a", "b", "c"]) == [],
          str(pool._ghost_members([], ["a", "b", "c"])))


def test_a_hidden_account_is_not_a_ghost(monkeypatch) -> None:
    """Hiding is a display decision, not a deletion — the credential still works.

    Judging by the visible rows alone marked a hidden-but-valid account as orphaned, and
    the panel then offered to remove it from the pool. Taking that offer would have
    dropped a working credential out of rotation because the user tidied the list.
    """
    rows = [{"id": "visible"}]
    monkeypatch.setattr(pool, "hidden_ids", lambda region=None: ["hidden-but-real"])
    ghosts = pool._ghost_members(rows, ["visible", "hidden-but-real"])
    check("hidden account is not a ghost", all(g["id"] != "hidden-but-real" for g in ghosts),
          str(ghosts))


def test_a_member_with_a_stored_credential_is_not_a_ghost(monkeypatch) -> None:
    """The credential store is the authority on whether an account exists.

    `rows` is a projection that omits hidden accounts and, under `fast`, may be narrowed;
    the store is the fact. A member holding a stored credential is servable even if the
    current row list does not happen to show it.

    Deliberately a credential with NO live token: reconcile asks "does this id still exist
    here", and an account mid-refresh is still an account. Calling it 失效 would send the
    user to re-add something they already have.
    """
    import credentials

    monkeypatch.setattr(pool, "hidden_ids", lambda region=None: [])
    monkeypatch.setattr(credentials, "load",
                        lambda: [{"id": "in-store", "backend": "domestic", "auth": {}}])
    ghosts = pool._ghost_members([{"id": "visible"}], ["visible", "in-store"])
    check("stored credential means not a ghost", ghosts == [], str(ghosts))


def test_summary_surfaces_both_fields() -> None:
    """The card reads `summary`, so the fields must reach it, not just the helpers."""
    summary = pool.summary()
    check("summary ok", summary.get("ok") is True, str(summary.get("error")))
    check("ghost_members present", "ghost_members" in summary, str(sorted(summary)))
    # A warning may or may not be present depending on this machine's state, but
    # when present it must carry a kind the card can branch on.
    warning = summary.get("warning")
    if warning is not None:
        check("warning has a kind", warning.get("kind") in ("no-candidate", "all-busy"),
              json.dumps(warning, ensure_ascii=False)[:120])


def main() -> int:
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

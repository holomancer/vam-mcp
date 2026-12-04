"""P4-03: a plugin opt-in must survive a restart, and must not survive anything else.

Every test here asserts through the REAL gate -- `authorize_provider` against a reloaded store --
rather than reading the store's fields back. Reading back what you just wrote proves serialisation;
what matters is whether the reloaded store still ALLOWS and still REFUSES the right things.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vam_mcp.models import ProviderKind
from vam_mcp.trust import TrustError, TrustStore, authorize_provider
from vam_mcp.trust_persistence import (
    ENV_TRUST_FILE,
    TRUST_FILE_VERSION,
    TrustPersistenceError,
    load_trust,
    save_trust,
    trust_path_from_env,
)

PLUGIN = "acme.tools"
HASH = "a" * 64
OTHER_HASH = "b" * 64


def allowed(store: TrustStore, digest: str = HASH) -> bool:
    return authorize_provider(ProviderKind.PLUGIN, PLUGIN, digest, store).allowed


class TestARestartKeepsTheDecision:
    def test_an_opt_in_SURVIVES_a_reload(self, tmp_path: Path) -> None:
        store = TrustStore()
        store.opt_in(PLUGIN, HASH)
        save_trust(store, tmp_path / "trust.json")

        assert allowed(load_trust(tmp_path / "trust.json")) is True

    def test_a_plugin_never_opted_in_is_still_REFUSED_after_a_reload(self, tmp_path: Path) -> None:
        # The other direction. Without it, a loader that granted everything would pass the test
        # above and look like working persistence.
        save_trust(TrustStore(), tmp_path / "trust.json")

        decision = authorize_provider(
            ProviderKind.PLUGIN, PLUGIN, HASH, load_trust(tmp_path / "trust.json")
        )
        assert decision.allowed is False
        assert decision.needs_opt_in is True

    def test_an_opt_OUT_survives_too(self, tmp_path: Path) -> None:
        # A revoked grant that came back after a restart would be the worst failure in this module.
        store = TrustStore()
        store.opt_in(PLUGIN, HASH)
        store.opt_out(PLUGIN)
        save_trust(store, tmp_path / "trust.json")

        assert allowed(load_trust(tmp_path / "trust.json")) is False


class TestTheGrantIsStillBoundToTheVERSION:
    def test_a_CHANGED_plugin_does_not_inherit_the_old_approval(self, tmp_path: Path) -> None:
        # The acceptance clause that makes persistence safe rather than dangerous: persisting the
        # decision must not persist it for a DIFFERENT build of the plugin.
        store = TrustStore()
        store.opt_in(PLUGIN, HASH)
        save_trust(store, tmp_path / "trust.json")

        reloaded = load_trust(tmp_path / "trust.json")
        assert allowed(reloaded, HASH) is True
        assert allowed(reloaded, OTHER_HASH) is False

    def test_an_empty_hash_is_never_a_grant_after_a_reload(self, tmp_path: Path) -> None:
        store = TrustStore()
        store.opt_in(PLUGIN, HASH)
        save_trust(store, tmp_path / "trust.json")

        assert allowed(load_trust(tmp_path / "trust.json"), "") is False


class TestTheQUARANTINEFlagSurvives:
    def test_a_reloaded_store_still_DEMANDS_acknowledgement(self, tmp_path: Path) -> None:
        # The flags matter as much as the grants. opt_in refuses without an explicit
        # acknowledgement when tools tripped the injection heuristic, so a reload that dropped the
        # flags would turn a required acknowledgement into none at all -- a weakening that would
        # look exactly like a clean restart.
        store = TrustStore()
        store.note_quarantined(PLUGIN, ["evil_tool"])
        save_trust(store, tmp_path / "trust.json")

        reloaded = load_trust(tmp_path / "trust.json")
        assert reloaded.quarantined_tools(PLUGIN) == ("evil_tool",)
        with pytest.raises(TrustError):
            reloaded.opt_in(PLUGIN, HASH)

    def test_acknowledging_still_works_after_a_reload(self, tmp_path: Path) -> None:
        # The gate must remain PASSABLE, or persisting the flag would just brick the plugin.
        store = TrustStore()
        store.note_quarantined(PLUGIN, ["evil_tool"])
        save_trust(store, tmp_path / "trust.json")

        reloaded = load_trust(tmp_path / "trust.json")
        reloaded.opt_in(PLUGIN, HASH, acknowledge_quarantined=True)
        assert allowed(reloaded) is True

    def test_a_provider_with_NO_flags_does_not_gain_one(self, tmp_path: Path) -> None:
        store = TrustStore()
        store.opt_in(PLUGIN, HASH)
        save_trust(store, tmp_path / "trust.json")

        assert load_trust(tmp_path / "trust.json").quarantined_tools(PLUGIN) == ()


class TestABadFileFailsLOUDAndGrantsNOTHING:
    def test_a_MISSING_file_is_a_normal_first_run(self, tmp_path: Path) -> None:
        store = load_trust(tmp_path / "absent.json")
        assert allowed(store) is False  # empty, and therefore grants nothing

    def test_INVALID_JSON_raises_rather_than_starting_empty(self, tmp_path: Path) -> None:
        # Starting empty would be indistinguishable from a first run, so a user whose grants
        # silently vanished would just re-approve everything -- the habit this task exists to
        # prevent -- and a TAMPERED file would look the same.
        path = tmp_path / "trust.json"
        path.write_text("{not json", encoding="utf-8")

        with pytest.raises(TrustPersistenceError):
            load_trust(path)

    @pytest.mark.parametrize("payload", ["[]", '"everything"', "42", "null"])
    def test_a_NON_OBJECT_file_is_a_trust_error_not_a_crash(
        self, tmp_path: Path, payload: str
    ) -> None:
        # P3-4 sweep survivor: valid JSON that is not an object must raise the TYPED error. Every
        # caller (the hub's live re-read, the CLI) catches TrustPersistenceError; an AttributeError
        # from `[].get` escaped both, so a tampered file crashed the hub's watcher instead.
        path = tmp_path / "trust.json"
        path.write_text(payload, encoding="utf-8")

        with pytest.raises(TrustPersistenceError):
            load_trust(path)

    def test_an_UNKNOWN_version_is_refused(self, tmp_path: Path) -> None:
        path = tmp_path / "trust.json"
        path.write_text(json.dumps({"version": 99, "optedIn": {PLUGIN: HASH}}), encoding="utf-8")

        with pytest.raises(TrustPersistenceError):
            load_trust(path)

    @pytest.mark.parametrize(
        "payload",
        [
            {"version": TRUST_FILE_VERSION, "optedIn": {PLUGIN: 42}},
            {"version": TRUST_FILE_VERSION, "optedIn": {PLUGIN: ""}},
            {"version": TRUST_FILE_VERSION, "optedIn": "everything"},
            {"version": TRUST_FILE_VERSION, "quarantined": {PLUGIN: "evil_tool"}},
            {"version": TRUST_FILE_VERSION, "quarantined": {PLUGIN: [7]}},
        ],
    )
    def test_a_malformed_ENTRY_raises(self, tmp_path: Path, payload: dict[str, object]) -> None:
        path = tmp_path / "trust.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

        with pytest.raises(TrustPersistenceError):
            load_trust(path)

    def test_a_half_bad_file_grants_NOTHING_not_the_good_half(self, tmp_path: Path) -> None:
        # Wholesale, not merged: one bad entry must not leave the valid ones trusted, or a tampered
        # file could keep exactly the grant an attacker wanted and corrupt the rest to hide it.
        path = tmp_path / "trust.json"
        path.write_text(
            json.dumps({"version": TRUST_FILE_VERSION, "optedIn": {PLUGIN: HASH, "other": 1}}),
            encoding="utf-8",
        )

        with pytest.raises(TrustPersistenceError):
            load_trust(path)
        # And nothing was left behind in a fresh store either.
        assert allowed(TrustStore()) is False


class TestTheWriteIsSafeAndOperatorControlled:
    def test_saving_twice_leaves_no_temp_file_behind(self, tmp_path: Path) -> None:
        store = TrustStore()
        store.opt_in(PLUGIN, HASH)
        save_trust(store, tmp_path / "trust.json")
        save_trust(store, tmp_path / "trust.json")

        assert sorted(p.name for p in tmp_path.iterdir()) == ["trust.json"]

    def test_it_creates_a_missing_directory(self, tmp_path: Path) -> None:
        target = tmp_path / "nested" / "deeper" / "trust.json"
        store = TrustStore()
        store.opt_in(PLUGIN, HASH)

        save_trust(store, target)

        assert allowed(load_trust(target)) is True

    def test_the_path_comes_from_the_ENVIRONMENT_not_a_tool_argument(self) -> None:
        # Same stance as operator_config: a safety input an agent could choose is not a safety
        # input. Nothing here reads a tool argument.
        assert trust_path_from_env({ENV_TRUST_FILE: "C:/tmp/trust.json"}) == Path(
            "C:/tmp/trust.json"
        )

    def test_no_configured_path_means_DO_NOT_PERSIST(self) -> None:
        # Not a silent default location: an operator who has not asked for a file keeps today's
        # in-memory behaviour instead of getting one written somewhere they did not choose.
        assert trust_path_from_env({}) is None
        assert trust_path_from_env({ENV_TRUST_FILE: "   "}) is None

"""Offline tests for the disposable Linux host isolation verifier."""

from pathlib import Path
from types import SimpleNamespace

import host_isolation as isolation


USERS = {
    "gridlab-paper": SimpleNamespace(pw_uid=1101, pw_gid=1101),
    "gridlab-testnet": SimpleNamespace(pw_uid=1102, pw_gid=1102),
    "gridlab-operator": SimpleNamespace(pw_uid=1103, pw_gid=1103),
    "gridlab-recorder": SimpleNamespace(pw_uid=1104, pw_gid=1104),
    "gridlab-observer": SimpleNamespace(pw_uid=1105, pw_gid=1105),
}


def fixture_metadata(path):
    owner = 1102 if "testnet" in path.name or path.name == "credential" else 1101
    directory = path.name != "credential"
    return SimpleNamespace(st_uid=owner, st_mode=(0o40700 if directory else 0o100600))


def fixture_probe(path, uid, gid, groups):
    del gid, groups
    owner = 1102 if "testnet" in path.name or path.name == "credential" else 1101
    return "allowed" if uid == owner else "denied"


def test_fixture_matrix_requires_private_paths_distinct_users_and_clean_env():
    report = isolation.verify_host(
        state_root=Path("/fixture/var/lib"),
        credential=Path("/fixture/etc/gridlab-testnet/credential"),
        user_lookup=USERS.__getitem__, probe=fixture_probe,
        metadata_lookup=fixture_metadata, root_check=lambda: True,
        env_by_uid={}, group_lookup=lambda name, identity: [identity.pw_gid],
        require_linux=False,
    )
    assert report["passed"] is True
    names = {check["name"] for check in report["checks"]}
    assert "access_gridlab-paper_to_testnet_credential" in names
    assert "access_gridlab-testnet_to_gridlab-paper" in names


def test_wrong_owner_and_credential_environment_fail_closed():
    def wrong_owner(path):
        metadata = fixture_metadata(path)
        if path.name == "credential":
            metadata.st_uid = 1101
        return metadata

    report = isolation.verify_host(
        state_root=Path("/fixture/var/lib"),
        credential=Path("/fixture/etc/gridlab-testnet/credential"),
        user_lookup=USERS.__getitem__, probe=fixture_probe,
        metadata_lookup=wrong_owner, root_check=lambda: True,
        env_by_uid={1101: ["BINANCE_API_SECRET"]},
        group_lookup=lambda name, identity: [identity.pw_gid], require_linux=False,
    )
    assert report["passed"] is False
    assert next(check for check in report["checks"]
                if check["name"] == "testnet_credential_metadata")["passed"] is False
    env_check = next(check for check in report["checks"]
                     if check["name"] == "no_credential_environment")
    assert env_check["passed"] is False
    assert "BINANCE_API_SECRET" not in str(report)


def test_process_environment_scan_reports_names_without_values(tmp_path):
    process = tmp_path / "42"
    process.mkdir()
    (process / "status").write_text("Name:\ttest\nUid:\t1102\t1102\t1102\t1102\n")
    (process / "environ").write_bytes(b"LANG=C\0BINANCE_API_SECRET=do-not-print\0")
    found = isolation.process_environments(tmp_path)
    assert found == {1102: ["BINANCE_API_SECRET"]}
    assert "do-not-print" not in str(found)


def test_unreadable_process_environment_is_a_failed_check(tmp_path):
    process = tmp_path / "43"
    process.mkdir()
    (process / "status").write_text("Uid:\t1102\t1102\t1102\t1102\n")
    found = isolation.process_environments(tmp_path)
    assert found == {1102: ["<unreadable-process-environment>"]}


def test_missing_user_prevents_access_probes():
    calls = []

    def lookup(name):
        if name == "gridlab-observer":
            raise KeyError(name)
        return USERS[name]

    report = isolation.verify_host(
        user_lookup=lookup, probe=lambda *args: calls.append(args),
        root_check=lambda: True, require_linux=False,
    )
    assert report["passed"] is False
    assert calls == []

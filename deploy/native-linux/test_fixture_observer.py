"""Offline tests for dual socket observation and durable local alert recovery."""


import pytest

from fixture_observer import AlertJournal, observe_once


def journal_at(tmp_path):
    directory = tmp_path / "observer-state"
    directory.mkdir()
    directory.chmod(0o700)
    return AlertJournal(directory / "alerts.jsonl", owner_uid=123,
                        owner_check=lambda metadata: True, private_check=lambda metadata: True,
                        sync_directory=lambda: None)


def test_observes_both_sockets_independently_and_recovers_persisted_alert(tmp_path):
    journal = journal_at(tmp_path)
    queried = []

    def query(path, server_uid):
        queried.append((path, server_uid))
        if path == "paper.sock":
            raise TimeoutError("offline")
        return {"connected": True, "evidence": "authenticated_peer_liveness_only"}

    configs = {
        "paper": {"socket": "paper.sock", "server_uid": 301},
        "testnet": {"socket": "testnet.sock", "server_uid": 302},
    }
    result = observe_once(configs, journal, query=query)
    assert len(queried) == 2
    assert result["observed"]["paper"]["ok"] is False
    assert result["observed"]["testnet"]["ok"] is True
    assert len(result["alerts"]) == 1

    restarted = AlertJournal(journal.path, owner_uid=123,
                             owner_check=lambda metadata: True, private_check=lambda metadata: True,
                             sync_directory=lambda: None)
    for alert_id in result["alerts"]:
        recovery = restarted.recover(alert_id)
        assert recovery["recovered"] is True
    assert len(restarted.records()) == 1


def test_authenticated_peers_do_not_create_alert(tmp_path):
    journal = journal_at(tmp_path)
    configs = {name: {"socket": f"{name}.sock", "server_uid": 301}
               for name in ("paper", "testnet")}
    result = observe_once(configs, journal,
                          query=lambda *_: {"connected": True,
                                            "evidence": "authenticated_peer_liveness_only"})
    assert result["alerts"] == []
    assert journal.records() == []


def test_alert_file_chain_corruption_fails_recovery(tmp_path):
    journal = journal_at(tmp_path)
    alert_id = journal.deliver("paper", "observation_failed", "TimeoutError")
    contents = journal.path.read_text(encoding="utf-8").replace("TimeoutError", "OSError")
    journal.path.write_text(contents, encoding="utf-8")
    with pytest.raises(ValueError, match="chain verification"):
        journal.recover(alert_id)

from unittest.mock import Mock

import pytest

from k8s import run_local


def test_port_preflight_reports_existing_listener(monkeypatch):
    connection = Mock()
    connect = Mock(side_effect=[ConnectionRefusedError(), connection])
    monkeypatch.setattr(run_local.socket, "create_connection", connect)

    with pytest.raises(RuntimeError, match="Local port 8500 is in use.*--stop-compose"):
        run_local.check_ports((8000, 8500))

    connection.close.assert_called_once()


def test_database_secret_is_created_once(monkeypatch):
    run = Mock(side_effect=["", "", None, "secret/inventory-secrets\n"])
    monkeypatch.setattr(run_local, "run", run)

    run_local.create_database_secret()
    run_local.create_database_secret()

    assert run.call_count == 4
    create = run.call_args_list[2]
    assert create.args[-4:] == ("secret", "generic", "inventory-secrets", "--from-env-file=/dev/stdin")
    values = dict(line.split("=", 1) for line in create.kwargs["input"].splitlines())
    assert set(values) == {"DB_PASSWORD", "JWT_SECRET", "FLASK_SECRET_KEY"}
    assert {len(value) for value in values.values()} == {64}
    assert len(set(values.values())) == 3


def test_missing_secret_does_not_replace_credentials_for_existing_volume(monkeypatch):
    run = Mock(side_effect=["", "persistentvolumeclaim/data-db-0\n"])
    monkeypatch.setattr(run_local, "run", run)

    with pytest.raises(RuntimeError, match="original DB_PASSWORD"):
        run_local.create_database_secret()

    assert run.call_count == 2


def test_failed_port_forward_cleans_up_other_processes(monkeypatch):
    web_forward = Mock()
    web_forward.poll.return_value = None
    api_forward = Mock()
    api_forward.poll.return_value = 1
    monkeypatch.setattr(run_local.subprocess, "Popen", Mock(side_effect=[web_forward, api_forward]))

    with pytest.raises(RuntimeError, match="api port forward exited with status 1"):
        run_local.forward_services({"web": 8000, "api": 8500})

    web_forward.terminate.assert_called_once()
    web_forward.wait.assert_called_once_with(timeout=5)
    api_forward.terminate.assert_not_called()
    api_forward.wait.assert_called_once_with(timeout=5)

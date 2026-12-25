"""BRIDGE_BUSY classification and read-only status probing for the browser bridge."""
import os
import types

import pytest

from kinolens.bridge import ipc, tools
from kinolens.bridge.policy import Failure


class FakePipeError(Exception):
    def __init__(self, winerror=None):
        super().__init__(winerror, "CreateNamedPipe")
        if winerror is not None:
            self.winerror = winerror


def test_create_pipe_errors_are_classified_not_all_bridge_busy():
    assert ipc._classify_create_error(FakePipeError(231)) == "BRIDGE_BUSY"
    assert ipc._classify_create_error(FakePipeError(121)) == "BRIDGE_BUSY"
    assert ipc._classify_create_error(FakePipeError(183)) == "BRIDGE_BUSY"
    assert ipc._classify_create_error(FakePipeError(5), exists=True) == "BRIDGE_BUSY"
    assert ipc._classify_create_error(FakePipeError(5), exists=False) == "BRIDGE_PERMISSION"
    assert ipc._classify_create_error(FakePipeError(13)) == "BRIDGE_PIPE_ERROR"
    assert ipc._classify_create_error(FakePipeError(None)) == "BRIDGE_PIPE_ERROR"
    assert ipc._classify_create_error(RuntimeError("unexpected")) == "BRIDGE_PIPE_ERROR"


def _raise_on_create(winerror=None):
    def fake_create(name, max_instances=1):
        raise FakePipeError(winerror)

    return fake_create


def test_listen_maps_permission_and_other_errors_separately(monkeypatch):
    monkeypatch.setattr(ipc, "_pipe_exists", lambda name: False)
    monkeypatch.setattr(ipc, "_create_pipe", _raise_on_create(5))
    with pytest.raises(Failure) as exc:
        ipc.listen(r"\\.\pipe\kinolens-test-permission")
    assert exc.value.code == "BRIDGE_PERMISSION"

    monkeypatch.setattr(ipc, "_pipe_exists", lambda name: True)
    with pytest.raises(Failure) as exc:
        ipc.listen(r"\\.\pipe\kinolens-test-existing")
    assert exc.value.code == "BRIDGE_BUSY"

    monkeypatch.setattr(ipc, "_create_pipe", _raise_on_create(13))
    with pytest.raises(Failure) as exc:
        ipc.listen(r"\\.\pipe\kinolens-test-error")
    assert exc.value.code == "BRIDGE_PIPE_ERROR"

    monkeypatch.setattr(ipc, "_create_pipe", _raise_on_create(None))
    with pytest.raises(Failure) as exc:
        ipc.listen(r"\\.\pipe\kinolens-test-unknown")
    assert exc.value.code == "BRIDGE_PIPE_ERROR"


@pytest.mark.skipif(os.name != "nt", reason="Windows pipe")
def test_status_channel_confirms_online_only_after_verified_handshake(monkeypatch):
    addr = ipc.address() + ".phase07-" + str(os.getpid())
    monkeypatch.setattr(ipc, "address", lambda: addr)
    link = ipc.Link("ext")
    try:
        before = ipc.probe_status("ext")
        assert before["state"] in ("offline", "unconfirmed")
        assert before["state"] != "online"
        handle = ipc.connect()
        try:
            ipc.write_pipe(handle, {"v": 1, "type": "HELLO", "extension": "ext"})
            assert ipc.read_pipe(handle)["type"] == "PING"
            ipc.write_pipe(handle, {"v": 1, "type": "PONG"})
            assert link.online.wait(3)
            status = ipc.probe_status("ext")
            assert status["state"] == "online" and status["online"] is True
            assert status["pid"] == os.getpid()
            assert status["extension"] == "ext"
            assert ipc.probe_status("other-extension")["state"] == "unconfirmed"
        finally:
            handle.Close()
    finally:
        link.close()


def test_probe_status_without_existing_instance_is_unconfirmed(monkeypatch):
    addr = ipc.address() + ".phase07-missing-" + str(os.getpid())
    monkeypatch.setattr(ipc, "address", lambda: addr)
    status = ipc.probe_status("ext", timeout_ms=50)
    assert status["state"] == "unconfirmed"


def _stub_config(monkeypatch):
    monkeypatch.setattr(tools, "Config", types.SimpleNamespace(
        load=lambda: types.SimpleNamespace(extension="a" * 32)))


class BusyLink:
    def __init__(self, extension):
        raise Failure("BRIDGE_BUSY")


class PermissionLink:
    def __init__(self, extension):
        raise Failure("BRIDGE_PERMISSION")


class PipeErrorLink:
    def __init__(self, extension):
        raise Failure("BRIDGE_PIPE_ERROR")


def test_check_accepts_existing_instance_verified_online(monkeypatch, capsys):
    _stub_config(monkeypatch)
    monkeypatch.setattr(tools, "Link", BusyLink)
    monkeypatch.setattr(tools, "probe_status", lambda ext: {"state": "online", "pid": 4321})
    assert tools.serve(check=True) == 0
    err = capsys.readouterr().err
    assert "Edge PING/PONG OK" in err and "existing MCP instance" in err and "4321" in err


def test_check_reports_existing_instance_but_unconfirmed_browser(monkeypatch, capsys):
    _stub_config(monkeypatch)
    monkeypatch.setattr(tools, "Link", BusyLink)
    monkeypatch.setattr(tools, "probe_status", lambda ext: {"state": "offline"})
    assert tools.serve(check=True) == 1
    err = capsys.readouterr().err
    assert err.startswith("BRIDGE_BUSY ") and "PING/PONG OK" not in err
    assert "无法确认浏览器连接" in err


def test_check_reports_permission_and_pipe_errors(monkeypatch, capsys):
    _stub_config(monkeypatch)
    monkeypatch.setattr(tools, "Link", BusyLink)
    monkeypatch.setattr(tools, "probe_status", lambda ext: {"state": "permission", "reason": "denied"})
    assert tools.serve(check=True) == 1
    assert capsys.readouterr().err.startswith("BRIDGE_PERMISSION ")
    monkeypatch.setattr(tools, "probe_status", lambda ext: {"state": "error", "reason": "boom"})
    assert tools.serve(check=True) == 1
    assert capsys.readouterr().err.startswith("BRIDGE_PIPE_ERROR ")
    monkeypatch.setattr(tools, "Link", PermissionLink)
    assert tools.serve(check=True) == 1
    assert capsys.readouterr().err.startswith("BRIDGE_PERMISSION ")
    monkeypatch.setattr(tools, "Link", PipeErrorLink)
    assert tools.serve(check=True) == 1
    assert capsys.readouterr().err.startswith("BRIDGE_PIPE_ERROR ")

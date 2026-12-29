from __future__ import annotations

import subprocess

from arc import tray


def test_start_tray_skips_headless_sessions(monkeypatch):
    monkeypatch.setattr(tray.sys, "platform", "linux")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)

    assert tray.start_tray() is None


def test_start_tray_requires_the_optional_qt_dependency(monkeypatch):
    monkeypatch.setattr(tray.sys, "platform", "linux")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(tray.importlib.util, "find_spec", lambda _name: None)

    assert tray.start_tray() is None


def test_start_tray_launches_the_companion_process(monkeypatch):
    monkeypatch.setattr(tray.sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(tray.importlib.util, "find_spec", lambda _name: object())

    expected = object()
    calls = []

    def fake_popen(args, **kwargs):
        calls.append((args, kwargs))
        return expected

    monkeypatch.setattr(tray.subprocess, "Popen", fake_popen)

    assert tray.start_tray() is expected
    assert calls[0][0] == [tray.sys.executable, "-m", "arc.tray", "--child"]
    assert calls[0][1]["stdin"] == subprocess.DEVNULL
    assert calls[0][1]["stdout"] == subprocess.DEVNULL
    assert calls[0][1]["stderr"] == subprocess.DEVNULL
    assert calls[0][1]["start_new_session"] is True


def test_stop_tray_terminates_and_waits_for_the_child():
    class FakeProcess:
        def __init__(self):
            self.terminated = False
            self.waited = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout):
            assert timeout == 2.0
            self.waited = True

    process = FakeProcess()
    tray.stop_tray(process)  # type: ignore[arg-type]

    assert process.terminated is True
    assert process.waited is True


def test_stop_tray_kills_a_child_that_does_not_exit():
    class FakeProcess:
        def __init__(self):
            self.killed = False
            self.wait_calls = 0

        def poll(self):
            return None

        def terminate(self):
            return None

        def wait(self, timeout):
            self.wait_calls += 1
            if self.wait_calls == 1:
                raise subprocess.TimeoutExpired("arc.tray", timeout)

        def kill(self):
            self.killed = True

    process = FakeProcess()
    tray.stop_tray(process)  # type: ignore[arg-type]

    assert process.killed is True
    assert process.wait_calls == 2

"""Tests for the interactive Pommerman Web Game & Live Arena Viewer (`pommerman_bench.web_game`)."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import threading
import urllib.request

import pytest

from pommerman_bench.core import Action
from pommerman_bench.runner import replay_game
from pommerman_bench.web_game import (
    WebGameSession,
    discover_replays,
    render_web_app_html,
    start_web_server,
)


def test_web_session_human_vs_bots_and_hints():
    session = WebGameSession(
        mode="team_radio",
        seed=7,
        max_steps=30,
        seat_specs=["human", "simple", "simple", "random"],
        human_seat=0,
    )
    try:
        snap0 = session.snapshot()
        assert snap0["human_seat"] == 0
        assert snap0["seats"] == ["human", "simple", "simple", "random"]
        assert snap0["config"]["mode"] == "team_radio"
        assert snap0["total_frames"] == 1
        assert len(snap0["hints"]) == 6
        assert snap0["frame"]["stats"]["alive"] == 4

        # Human drops a bomb (action 5) with radio [2, 5], then steps a few ticks
        snap1 = session.step(human_action=Action.Bomb.value, human_radio=[2, 5])
        assert snap1["total_frames"] == 2
        assert snap1["frame"]["step"] == 1
        assert snap1["frame"]["actions"][0] == Action.Bomb.value
        assert snap1["frame"]["radio"][0] == [2, 5]
        assert len(snap1["frame"]["bombs"]) >= 1
        # Danger projection should include bomb's blast cells
        assert len(snap1["frame"]["danger"]) > 0

        for act in (Action.Right.value, Action.Down.value, Action.Stop.value):
            snap = session.step(human_action=act, human_radio=[0, 0])
            if snap["done"]:
                break

        # Frame scrubbing works cleanly
        f0 = session.get_frame(0)
        assert f0["k"] == 0 and f0["step"] == 0

        # Canonical game log verifies deterministically via replay_game
        gl = session.build_game_log()
        states = replay_game(gl, verify_digests=True)
        assert len(states) == len(gl["steps"]) + 1
    finally:
        session.close()


def test_web_session_spectate_and_export_archive_and_html(tmp_path: Path):
    session = WebGameSession(
        mode="ffa",
        seed=11,
        max_steps=15,
        seat_specs=["simple", "simple", "random", "random"],
        human_seat=None,
    )
    try:
        snap = session.snapshot()
        assert snap["human_seat"] is None
        assert snap["hints"] == []

        while not snap["done"]:
            snap = session.step()

        assert snap["done"] is True
        assert snap["outcome"] is not None
        assert snap["frame"]["step"] <= 15

        # Export standalone replay.html
        html_doc = session.export_replay_html()
        assert "<!doctype html>" in html_doc.lower()
        assert "pommerman-replay/1" in html_doc

        # Save full archive & discover it via discover_replays
        saved = session.save_archive(tmp_path)
        assert saved["ok"] is True
        assert Path(saved["archive_dir"]).exists()
        assert Path(saved["replay_html"]).exists()

        found = discover_replays([tmp_path])
        assert len(found) == 1
        assert found[0]["mode"] == "ffa"
        assert found[0]["seed"] == 11
    finally:
        session.close()


def test_web_html_self_contained_and_valid_js():
    html_doc = render_web_app_html()
    assert "<!doctype html>" in html_doc.lower()
    # Zero external CDN links
    assert "https://" not in html_doc
    assert "http://" not in html_doc
    # Extract inline script and verify JS syntax with node if available
    scripts = re.findall(r"<script>(.*?)</script>", html_doc, flags=re.S)
    assert len(scripts) == 1
    try:
        proc = subprocess.run(
            ["node", "--check"],
            input=scripts[0],
            text=True,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError:
        pytest.skip("node not installed")
    assert proc.returncode == 0, f"JS syntax error: {proc.stderr}"


def test_web_server_http_api_roundtrip(tmp_path: Path):
    import http.client

    session = WebGameSession(
        mode="team",
        seed=3,
        max_steps=10,
        seat_specs=["human", "random", "simple", "random"],
        human_seat=0,
    )
    try:
        try:
            srv = start_web_server(
                session,
                host="127.0.0.1",
                port=0,
                replay_dirs=[tmp_path],
                export_dir=tmp_path,
            )
        except PermissionError:
            pytest.skip("Loopback bind blocked by sandbox")

        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            def _req(method: str, path: str, body: dict | None = None):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    raw = json.dumps(body).encode("utf-8") if body is not None else None
                    hdrs = {"Content-Type": "application/json"} if raw is not None else {}
                    conn.request(method, path, body=raw, headers=hdrs)
                    resp = conn.getresponse()
                    return resp.status, resp.read()
                finally:
                    conn.close()

            try:
                status, data = _req("GET", "/")
            except (PermissionError, OSError):
                pytest.skip("Loopback connect blocked by sandbox")

            assert status == 200
            assert b"Pommerman Arena" in data

            status, data = _req("GET", "/api/state")
            assert status == 200
            state = json.loads(data.decode("utf-8"))
            assert state["human_seat"] == 0
            assert state["frame"]["step"] == 0

            status, data = _req("POST", "/api/step", {"action": 5})
            assert status == 200
            stepped = json.loads(data.decode("utf-8"))
            assert stepped["ok"] is True
            assert stepped["frame"]["step"] == 1

            status, data = _req("POST", "/api/export/save", {})
            assert status == 200
            saved = json.loads(data.decode("utf-8"))
            assert saved["ok"] is True
            assert Path(saved["replay_html"]).exists()

            status, data = _req("GET", "/api/replays")
            assert status == 200
            replays = json.loads(data.decode("utf-8"))
            assert replays["ok"] is True
            assert len(replays["replays"]) == 1

            status, data = _req("GET", "/api/export/html")
            assert status == 200
            assert b"pommerman-replay/1" in data
        finally:
            srv.shutdown()
            srv.server_close()
    finally:
        session.close()

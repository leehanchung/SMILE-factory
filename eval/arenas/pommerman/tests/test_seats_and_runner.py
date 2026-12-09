"""Tests for seats (code subprocess + timeout, LLM providers, WebSocket server), runner, replay, and CLIs."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from pommerman_bench.agents import SimpleAgent
from pommerman_bench.core import Action, PommermanConfig, PommermanEnv
from pommerman_bench.run import main as run_cli_main
from pommerman_bench.runner import read_jsonl, replay_game, run_match, write_jsonl
from pommerman_bench.seats import (
    AnthropicProvider,
    CodeSeat,
    GeminiProvider,
    LLMSeat,
    OpenAICompatProvider,
    format_obs_ascii,
    format_obs_json,
    make_seat,
    parse_llm_action,
)
from pommerman_bench.server import MatchServer, run_remote_client
from pommerman_bench.cli_try import main as try_cli_main
from pommerman_bench.cli_play import main as play_cli_main


def test_code_seat_fast_and_timeout_recovery(tmp_path: Path) -> None:
    """CodeSeat executes valid agent.py in subprocess and enforces measured wall-clock timeout."""
    fast_agent = tmp_path / "fast_agent.py"
    fast_agent.write_text("def act(obs):\n    return 4\n", encoding="utf-8")

    slow_agent = tmp_path / "slow_agent.py"
    slow_agent.write_text(
        "import time\n"
        "def act(obs):\n"
        "    if obs.get('step_count', 0) == 0:\n"
        "        time.sleep(0.25)\n"
        "    return 2\n",
        encoding="utf-8",
    )

    cfg = PommermanConfig.from_mode("team", max_steps=5)
    env = PommermanEnv(cfg)
    obs = env.reset(seed=0)

    fast_seat = CodeSeat(fast_agent, timeout_ms=200)
    try:
        fast_seat.reset(0, cfg, seed=0)
        sa = fast_seat.act(obs[0], timeout_ms=200)
        assert sa.action == 4
        assert not sa.timed_out
        assert sa.latency_ms < 200.0
    finally:
        fast_seat.close()

    slow_seat = CodeSeat(slow_agent, timeout_ms=50)
    try:
        slow_seat.reset(0, cfg, seed=0)
        sa0 = slow_seat.act(obs[0], timeout_ms=50)
        assert sa0.timed_out is True
        assert sa0.action == Action.Stop.value
        assert sa0.latency_ms >= 45.0

        # Step 1 should recover cleanly after worker recycle and return 2
        obs1, _, _, _ = env.step([0, 0, 0, 0])
        sa1 = slow_seat.act(obs1[0], timeout_ms=500)
        assert sa1.timed_out is False
        assert sa1.action == 2
    finally:
        slow_seat.close()


def test_llm_providers_and_obs_encodings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify OpenAI-compat (vLLM/SGLang), Anthropic, and Gemini adapters with mocked HTTP."""
    env = PommermanEnv(mode="team")
    obs = env.reset(seed=1)[0]

    ascii_txt = format_obs_ascii(obs, 0)
    assert "You are Agent 0" in ascii_txt
    assert "Legend:" in ascii_txt
    json_txt = format_obs_json(obs, 0)
    assert json.loads(json_txt)["seat_id"] == 0

    assert parse_llm_action('{"action": 3}') == (3, None)
    assert parse_llm_action('{"action": "BOMB", "radio": [2, 5]}', is_radio=True) == (5, (2, 5))
    assert parse_llm_action("I will move LEFT now") == (3, None)

    # OpenAI-compatible mock
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-never-logged")
    calls = []

    def mock_openai(url, headers, body, timeout_s):
        calls.append((url, headers, body))
        return {
            "choices": [{"message": {"content": '{"action": 4}'}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 8},
        }

    oa = OpenAICompatProvider("gpt-4o-mini", http_post=mock_openai)
    assert oa.has_credentials()
    seat_oa = LLMSeat("openai/gpt-4o-mini", obs_encoding="ascii", provider=oa)
    seat_oa.reset(0, env.config, seed=1)
    sa = seat_oa.act(obs)
    assert sa.action == 4
    assert sa.prompt_tokens == 120 and sa.completion_tokens == 8
    assert sa.cost_usd > 0.0
    assert calls[0][0].endswith("/chat/completions")

    # Anthropic mock
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anth-key")

    def mock_anth(url, headers, body, timeout_s):
        return {
            "content": [{"type": "text", "text": '{"action": 5}'}],
            "usage": {"input_tokens": 90, "output_tokens": 6},
        }

    anth = AnthropicProvider("claude-haiku-4-5", http_post=mock_anth)
    seat_anth = LLMSeat("anthropic/claude-haiku-4-5", obs_encoding="json", provider=anth)
    seat_anth.reset(0, env.config, seed=1)
    sa_anth = seat_anth.act(obs)
    assert sa_anth.action == 5
    assert sa_anth.prompt_tokens == 90

    # Gemini mock
    monkeypatch.setenv("GEMINI_API_KEY", "test-gem-key")

    def mock_gem(url, headers, body, timeout_s):
        return {
            "candidates": [{"content": {"parts": [{"text": '{"action": 1}'}]}}],
            "usageMetadata": {"promptTokenCount": 80, "candidatesTokenCount": 4},
        }

    gem = GeminiProvider("gemini-2.5-flash", http_post=mock_gem)
    seat_gem = LLMSeat("gemini/gemini-2.5-flash", provider=gem)
    seat_gem.reset(0, env.config, seed=1)
    sa_gem = seat_gem.act(obs)
    assert sa_gem.action == 1
    assert sa_gem.prompt_tokens == 80


def test_run_cli_skip_if_no_key(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    rc = run_cli_main(
        [
            "--seats",
            "llm:openai/gpt-4o-mini,simple,simple,random",
            "--max-steps",
            "10",
            "--skip-if-no-key",
        ]
    )
    assert rc == 0
    assert "SKIP:" in capsys.readouterr().out


def test_match_runner_jsonl_and_deterministic_replay(tmp_path: Path) -> None:
    """Game logs replay step-by-step with verified state digests and zero agent re-execution."""
    out_jsonl = tmp_path / "match.jsonl"
    rc = run_cli_main(
        [
            "--seats",
            "simple,random,simple,random",
            "--mode",
            "team",
            "--seed",
            "42",
            "--episodes",
            "2",
            "--out",
            str(out_jsonl),
        ]
    )
    assert rc == 0
    logs = read_jsonl(out_jsonl)
    assert len(logs) == 2
    for log in logs:
        states = replay_game(log, verify_digests=True)
        assert len(states) == len(log["steps"]) + 1
        assert states[-1].step_count == log["outcome"]["total_steps"]


def test_yaml_config_runner(tmp_path: Path) -> None:
    cfg_yaml = tmp_path / "match.yaml"
    cfg_yaml.write_text(
        "mode: ffa\n"
        "seed: 7\n"
        "episodes: 1\n"
        "max_steps: 25\n"
        "seats:\n"
        "  - simple\n"
        "  - random\n"
        "  - stop\n"
        "  - random\n",
        encoding="utf-8",
    )
    assert run_cli_main(["--config", str(cfg_yaml)]) == 0


class _FakeWebSocket:
    """In-memory bidirectional WebSocket pair for sandbox-safe protocol tests."""

    def __init__(self, rx: asyncio.Queue, tx: asyncio.Queue) -> None:
        self._rx = rx
        self._tx = tx
        self._closed = asyncio.Event()

    async def send(self, data: str) -> None:
        await self._tx.put(data)

    async def recv(self) -> str:
        return await self._rx.get()

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self._closed.set()

    async def wait_closed(self) -> None:
        await self._closed.wait()


async def test_websocket_match_server_protocol_in_memory() -> None:
    """Authoritative MatchServer runs full JSON seat protocol + replayable log without TCP."""
    cfg = PommermanConfig.from_mode("team", max_steps=15)
    server = MatchServer(
        ["remote", "random", "simple", "random"],
        cfg,
        seed=5,
        timeout_ms=500,
    )
    q_c2s: asyncio.Queue = asyncio.Queue()
    q_s2c: asyncio.Queue = asyncio.Queue()
    server_ws = _FakeWebSocket(rx=q_c2s, tx=q_s2c)
    client_ws = _FakeWebSocket(rx=q_s2c, tx=q_c2s)
    remote_agent = SimpleAgent(seed=99)

    async def fake_client():
        await client_ws.send(json.dumps({"type": "join", "seat_id": 0, "name": "ws-simple"}))
        ack = json.loads(await client_ws.recv())
        assert ack == {"type": "joined", "seat_id": 0}
        while True:
            msg = json.loads(await client_ws.recv())
            if msg["type"] == "act":
                from pommerman_bench.seats.protocol import deserialize_obs

                act = remote_agent.act(deserialize_obs(msg["obs"]))
                await client_ws.send(json.dumps({"type": "action", "action": act, "radio": None}))
            elif msg["type"] == "game_over":
                await server_ws.close()
                return msg

    handler_task = asyncio.create_task(server._handle_client(server_ws))
    client_task = asyncio.create_task(fake_client())
    # Wait for join without starting a real TCP listener
    await asyncio.wait_for(server._all_joined.wait(), timeout=5.0)
    server._server = object()  # prevent start() from opening TCP socket
    try:
        game_log = await server.run_match(join_timeout_s=5.0)
        client_res = await client_task
        await handler_task
    finally:
        server._server = None
        await server.close()

    assert client_res["type"] == "game_over"
    assert game_log["seats"][0] == "ws-simple"
    assert len(game_log["steps"]) > 0
    states = replay_game(game_log, verify_digests=True)
    assert len(states) == len(game_log["steps"]) + 1


async def test_websocket_match_server_tcp_loopback() -> None:
    """Real TCP WebSocket server + client test (skipped only when sandbox blocks loopback TCP)."""
    cfg = PommermanConfig.from_mode("team", max_steps=10)
    server = MatchServer(
        ["remote", "random", "simple", "random"],
        cfg,
        seed=5,
        timeout_ms=1000,
        host="127.0.0.1",
        port=0,
    )
    try:
        port = await server.start()
    except PermissionError:
        pytest.skip("Sandbox blocks loopback TCP bind")
    url = f"ws://127.0.0.1:{port}"
    remote_agent = SimpleAgent(seed=99)

    try:
        server_task = asyncio.create_task(server.run_match(join_timeout_s=5.0))
        try:
            client_res = await run_remote_client(url, remote_agent.act, seat_id=0, name="ws-tcp")
        except PermissionError:
            server_task.cancel()
            pytest.skip("Sandbox blocks loopback TCP connect")
        game_log = await server_task
    finally:
        await server.close()

    assert client_res["type"] == "game_over"
    assert game_log["seats"][0] == "ws-tcp"
    replay_game(game_log, verify_digests=True)


def test_cli_try_budget_and_cli_play_session(tmp_path: Path) -> None:
    """Verify Track C pommerman-try budget enforcement and Track A pommerman-play loop."""
    agent_py = tmp_path / "agent.py"
    agent_py.write_text(
        "from pommerman_bench.agents import SimpleAgent\n"
        "_A = SimpleAgent(seed=0)\n"
        "def act(obs):\n"
        "    return _A.act(obs)\n",
        encoding="utf-8",
    )
    budget_file = tmp_path / "budget.json"
    assert (
        try_cli_main(
            [
                "--agent",
                str(agent_py),
                "--opponents",
                "random,random",
                "--episodes",
                "2",
                "--max-steps",
                "30",
                "--budget",
                "3",
                "--budget-file",
                str(budget_file),
            ]
        )
        == 0
    )
    # Requesting 2 more exceeds budget 3 (2 used, 1 left)
    assert (
        try_cli_main(
            [
                "--agent",
                str(agent_py),
                "--opponents",
                "random,random",
                "--episodes",
                "2",
                "--budget",
                "3",
                "--budget-file",
                str(budget_file),
            ]
        )
        == 1
    )

    # Track A turn-based CLI
    session_file = tmp_path / "session.json"
    log_file = tmp_path / "tracka.jsonl"
    assert (
        play_cli_main(
            [
                "--session",
                str(session_file),
                "--log",
                str(log_file),
                "init",
                "--mode",
                "team",
                "--seed",
                "1",
                "--max-steps",
                "5",
                "--others",
                "random,simple,random",
            ]
        )
        == 0
    )
    assert play_cli_main(["--session", str(session_file), "obs"]) == 0
    for _ in range(5):
        assert (
            play_cli_main(
                ["--session", str(session_file), "--log", str(log_file), "act", "0"]
            )
            == 0
        )
    logs = read_jsonl(log_file)
    assert len(logs) == 1
    replay_game(logs[0], verify_digests=True)

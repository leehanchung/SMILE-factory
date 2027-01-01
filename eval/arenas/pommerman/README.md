# Pommerman Bench

A faithful, gym-free Pommerman engine, concurrent 4-model arena, tamper-resistant referee & multi-agent BenchFlow rendezvous server, self-contained HTML5 experience replay viewer, Bradley–Terry rating ladder, and BenchFlow task suite for measuring spatio-temporal planning, latency-bounded control, teammate coordination, and code-as-policy synthesis.

## Key Capabilities

1. **Up to 4 models competing concurrently** in **FFA** (4-way free-for-all), **Team** (2v2 with 9×9 Fog-of-War), and **TeamRadio** (2v2 + 2-word radio comms):
   - Direct concurrent runner (`pommerman-run` / `pommerman-arena --backend direct`) queries all alive seats in parallel (`ThreadPoolExecutor`, `--concurrency 4`) with hard per-seat timeout fallbacks (`Stop (0)`).
   - Host-side multi-agent BenchFlow rendezvous server (`pommerman-referee` + `pommerman-arena --backend benchflow`) runs 1 to 4 concurrent BenchFlow agent containers (`seat-0..seat-3`, each with its own `--agent` / `--model` and seat token) synchronized on the same live match with `step_timeout_s` timeout fallback.
2. **Self-contained HTML5 experience replay viewer (`pommerman-replay`)**:
   - Zero external CDN dependencies (works offline by opening `replay.html` directly, or via `--serve`).
   - 11×11 high-DPI Canvas rendering of Rigid walls, Wood crates, Power-ups (`+B`, `+R`, `K`), Bombs with live fuse countdowns & owner rings, toggleable deterministic blast/danger projection overlay, Flames, hidden items (God view), 4 color-coded agents, and TeamRadio bubbles.
   - **God View** + **Seat 0–3 Fog-of-War (9×9)** perspective switcher, timeline scrubber with death/timeout markers, speed selector (`0.5x–8x`), keyboard shortcuts (`Space`, `←`/`→`, `Home`/`End`, `D`, `H`, `0–4`), and synchronized **Per-Agent Trace Inspector** (thoughts, prompts, raw outputs, retries/errors, BenchFlow ACP tool calls, and match metrics).
3. **BenchFlow v0.6.5 (schema 1.3) compatibility**:
   - Track C (code-as-policy), Track A referee-backed single-agent arena (`ffa`, `team`, `team_radio`), and multi-agent rendezvous seat tasks (`seat-0..seat-3`), validated with `bench tasks check`.
4. **Complete whole-gameplay & per-agent trace archiving**:
   - Every arena match writes a digest-verified whole-gameplay trace (`match_trace.json`, `match.jsonl`), HMAC-chained referee event log + per-step checkpoints (`state/`), individual per-seat JSONL traces (`agents/seat_<id>_<name>.jsonl`), raw BenchFlow trajectories (`benchflow/seat_<id>/`), and `replay.html`.

---

## Authoritative Rules & Upstream Citations

All core mechanics are ported directly from [`MultiAgentLearning/playground`](https://github.com/MultiAgentLearning/playground) (upstream commit pinned in `tests/fixtures/upstream_oracle.json`), with **zero `gym` dependency** and **no I/O in the step loop** (`pommerman_bench.core` depends on `numpy` + Python stdlib only):

| Rule | Value / Behavior | Upstream Citation |
|---|---|---|
| Board & layout | 11×11 symmetric grid: 36 Rigid, 36 Wood, 20 hidden items, corner spawns `(1,1)`, `(9,1)`, `(9,9)`, `(1,9)`, breathing room, guaranteed wood corridors, `<= 4` inaccessible passages | `pommerman/constants.py:8-11`, `pommerman/utility.py:39-201` |
| Episode length | 800 steps (`--max-steps` overridable) | `pommerman/constants.py:29`, `pommerman/forward_model.py:576` |
| Action space | 6 discrete actions: `0`=Stop, `1`=Up, `2`=Down, `3`=Left, `4`=Right, `5`=Bomb | `pommerman/constants.py:118-126` |
| Teams | Team 0 = seats `(0, 2)` (diagonal corners); Team 1 = seats `(1, 3)` | `pommerman/characters.py:38-45`, `pommerman/forward_model.py:659-664` |
| Bomb fuse | Spawned with `life = DEFAULT_BOMB_LIFE + 1 = 10`; ticked to `9` on placement step; explodes at `0` | `pommerman/constants.py:19`, `pommerman/characters.py:50`, `pommerman/forward_model.py:433-435` |
| Flame lifecycle | Spawned with `life = 2`; lethal on ticks `2 -> 1 -> 0 -> removed` (`obs["flame_life"] = life + 1`); removal reveals hidden item under destroyed wood | `pommerman/characters.py:167`, `pommerman/forward_model.py:135-157, 475, 522-525` |
| Blast rays & chains | Cardinal cross of radius `blast_strength - 1` (origin included); stops before Rigid, destroys Wood and stops; bombs hit by flames detonate on the same tick | `pommerman/characters.py:137-145`, `pommerman/forward_model.py:441-467` |
| Power-ups | `ExtraBomb` (+1 ammo, max 10), `IncrRange` (+1 blast strength, capped at `agent_view_size or 10` — `4` in Team/TeamRadio, `10` in FFA), `Kick` (`can_kick = True`) | `pommerman/characters.py:54-55, 84-91`, `pommerman/envs/v0.py:188` |
| Movement, collisions & kicking | Border crossings revert; multi-agent/bomb collisions iteratively revert; `can_kick` slides bombs until wall/powerup/entity/edge; boomerang kicks undo cleanly | `pommerman/forward_model.py:170-428` |
| Partial observability (Team 2018) | 9×9 window (`agent_view_size = 4`) centered on agent; outside tiles masked to `Fog (5)`, bombs/flames outside view zeroed | `pommerman/configs.py:80-99`, `pommerman/forward_model.py:498-555` |
| Radio (TeamRadio 2019) | 2 words per step from vocabulary `{0..7}`, delivered to teammate in `obs["message"]` | `pommerman/constants.py:30-31`, `pommerman/envs/v2.py:75-100` |

### Oracle Parity Verification

`tests/test_oracle_parity.py` replays 6 golden traces recorded from upstream `MultiAgentLearning/playground` (`tests/fixtures/upstream_oracle.json`) through both `PommermanEnv.step()` and the pure functional `forward(state, actions)` API, asserting exact equality of `board`, `bombs`, `flames`, hidden `items`, `agents`, `observations`, `rewards`, `done`, and `info` at every step.

---

## Supported Seat Specs

All 4 seats share a unified turn protocol (`pommerman_bench.seats.protocol`):

- `simple`, `random`, `stop` — in-process rule-based anchors.
- `code:<path.py>` — Python module exposing `act(obs) -> int` in a persistent subprocess with measured wall-clock budget (`--timeout-ms 100`).
- `llm:<provider>/<model>` — direct API seat supporting `openai/<model>`, `vllm/<model>`, `sglang/<model>`, `openai-compat/<model>`, `anthropic/<model>`, and `gemini/<model>` (API keys read strictly from environment variables). Extracts `<think>` / JSON `"thought"`, supports `--max-retries`, tracks tokens & cost.
- `agy:<model>` — one-shot `agy` CLI seat running inside a fresh empty sandboxed cwd with tools disabled.
- `claude:<model>` — one-shot `claude -p` CLI seat running with `--tools ""`, `--no-session-persistence`, and hooks disabled.
- `bf:<agent>/<model>` (for `pommerman-arena --backend benchflow`) — launches a full BenchFlow agent container (e.g., `bf:claude/claude-sonnet-4-5`, `bf:codex/gpt-5.4`, `bf:pi/vllm/qwen35-2b-base`, `bf:oracle/simple`) connected to the host TCP rendezvous server.
- `remote` (for `pommerman-server`) — WebSocket client seat (`ws://host:port`).

---

## Unified Match Archive & Trace Layout

Every arena match (`pommerman-arena` or `pommerman-run --trace-dir ... --replay`) writes a self-contained directory `<out>/match_<id>/`:

```text
match_<id>/
├── match_trace.json               # Whole-gameplay trace + digest-verified manifest + metrics
├── match.jsonl                    # Single-line JSONL compatible with runner.read_jsonl / ladder
├── replay.html                    # Standalone interactive HTML5 Canvas experience replay viewer
├── agents/
│   ├── seat_0_<sanitized>.jsonl   # Per-turn trace: obs (ASCII+struct), prompt, thought, raw, action,
│   ├── seat_1_<sanitized>.jsonl   #   radio, retries, error, latency_ms, timed_out, danger, tokens, cost
│   ├── seat_2_<sanitized>.jsonl
│   └── seat_3_<sanitized>.jsonl
├── benchflow/                     # Present when run via BenchFlow rendezvous
│   └── seat_<0..3>/
│       ├── trajectory/acp_trajectory.jsonl
│       ├── trajectory/llm_trajectory.jsonl
│       ├── result.json
│       └── verifier/rubric.json
└── state/                         # Present for referee / rendezvous runs
    ├── task.json
    ├── events.jsonl               # HMAC-SHA256 hash-chained event log
    ├── ckpt/step_0000.pkl         # Per-step verified checkpoints
    └── game_log.json
```

Any saved gameplay trace can be deterministically verified without re-running agents via `pommerman_bench.runner.replay_game(game_log, verify_digests=True)`.

---

## CLI Commands & Examples

Run commands from `eval/arenas/pommerman/` (or via `uv run --project eval/arenas/pommerman ...` from the repo root):

### 1. Test suite
```bash
uv run --extra dev pytest
```

### 2. Run a 4-model concurrent arena match (direct) + auto-generate `replay.html`
```bash
# 4 scripted seats (smoke test, TeamRadio)
uv run pommerman-arena \
  --seats simple,random,simple,random \
  --mode team_radio --seed 42 --max-steps 80 \
  --out .scratch/smoke_arena

# Up to 4 live models competing concurrently in FFA
uv run pommerman-arena \
  --seats llm:openai/gpt-4o-mini,llm:anthropic/claude-haiku-4-5,llm:gemini/gemini-2.5-flash,claude:claude-sonnet-4-5 \
  --mode ffa --seed 0 --max-steps 100 --concurrency 4 \
  --out .scratch/arena_live
```

### 3. Run a 4-model multi-container BenchFlow rendezvous match
```bash
uv run pommerman-arena \
  --seats bf:claude/claude-sonnet-4-5,bf:codex/gpt-5.4,bf:pi/vllm/qwen35-2b-base,simple \
  --mode ffa --seed 7 --max-steps 60 --step-timeout-s 90 \
  --out ../../_runs/pommerman_arena
```
Or via the `eval/_tooling/Makefile` shortcut:
```bash
make -C eval/_tooling pommerman-arena \
  SEATS=simple,random,simple,random MODE=team_radio SEED=42 MAX_STEPS=80
```

### 4. Generate & verify BenchFlow task specifications
```bash
# Generate Track C + Track A demo + single-agent referee arena tasks (FFA, Team, TeamRadio)
make -C eval/_tooling gen-pommerman

# Generate 4 per-seat multi-agent rendezvous tasks for a host TCP referee
uv run --project eval/arenas/pommerman python eval/_tooling/scripts/gen_pommerman_tasks.py \
  --only arena-multi --match-id demo4 --mode ffa --seed 7 \
  --addr tcp:host.docker.internal:18765

# Validate generated tasks with BenchFlow CLI
for d in eval/benchmarks/pommerman/tasks/*; do bench tasks check "$d"; done

# Run single-agent referee arena tasks via BenchFlow
make -C eval/_tooling eval BENCHMARK=pommerman AGENT=claude MODEL=claude-sonnet-4-5 \
  BF_ARGS="--include pommerman-arena-single-team"
```

### 5. Play Live in Browser (`pommerman-web`) & Watch Replays (`pommerman-replay`)
```bash
# Launch the interactive Pommerman Web Game & Live Arena Viewer (play vs bots, spectate, or browse replays)
uv run pommerman-web --open
# Or from repo root:
make -C eval/_tooling pommerman-web

# Start in Team 2v2 playing as Seat 0 against 3 SimpleAgents, or spectate 4 bots live:
uv run pommerman-web --mode team --human-seat 0 --seats human,simple,simple,simple --port 8765
uv run pommerman-web --spectate --mode ffa --seats simple,simple,random,random --port 8765

# Render standalone offline replay.html from any match archive dir, match_trace.json, BenchFlow rollout, or .jsonl
uv run pommerman-replay .scratch/smoke_arena/match_smoke_team_radio

# Render and serve locally over HTTP
uv run pommerman-replay .scratch/smoke_arena/match_smoke_team_radio --serve --port 8080

# Or open a standalone HTML replay directly in any browser (zero internet required)
open .scratch/smoke_arena/match_smoke_team_radio/replay.html
```

### 6. Direct runner (`pommerman-run`) & 2v2 Bradley–Terry Rating Ladder
```bash
uv run pommerman-run \
  --seats simple,simple,random,random \
  --mode team --seed 0 --episodes 3 --concurrency 4 \
  --trace-dir .scratch/run_archive --replay \
  --out .scratch/smoke.jsonl

uv run pommerman-ladder \
  --agents random,simple,stop \
  --mode team --schedule round-robin --games-per-pair 4 \
  --seed 0 --out .scratch/ladder
```

### 7. Standalone Referee & Verifier CLIs (used inside containers or host rendezvous)
```bash
# Start host TCP rendezvous referee
uv run pommerman-referee serve \
  --task match_spec.json --state-dir /tmp/pom_state \
  --listen tcp:0.0.0.0:18765 --admin tcp:127.0.0.1:18766

# Play one seat via CLI (uses $POMMERMAN_ADDR & $POMMERMAN_TOKEN)
POMMERMAN_ADDR=tcp:127.0.0.1:18765 POMMERMAN_TOKEN=<tok> uv run pommerman-play obs
POMMERMAN_ADDR=tcp:127.0.0.1:18765 POMMERMAN_TOKEN=<tok> uv run pommerman-play act 4 --thought "escape blast"

# Verify integrity & score
uv run pommerman-verify --task task.json --state-dir /tmp/pom_state \
  --admin tcp:127.0.0.1:18766 --out /tmp/pom_verify
```

---

## Referee Security & Integrity Verification

For single-agent BenchFlow tasks (`pommerman-arena-single-*`):
- `environment.setup_commands` spawns `pommerman-referee` as `root`, listening on `unix:/run/pommerman/referee.sock` (0666) with state in `/var/lib/pommerman/state` (0700) and a root-only admin socket `unix:/var/lib/pommerman/admin.sock` (0600).
- Every RPC, step, timeout, and per-step checkpoint is appended to an HMAC-SHA256 hash-chained `events.jsonl`.
- `pommerman-verify` (running as `root`) checks: (1) HMAC chain validity, (2) live chain-head attestation over the admin socket, (3) `game_log.json` step parity with the chain, (4) full deterministic `replay_game(..., verify_digests=True)`, (5) every checkpoint file's SHA-256 & replayed state digest, and (6) ACP trajectory tamper scan. Any integrity failure forces reward `0.0` with `flags.tamper = true`.

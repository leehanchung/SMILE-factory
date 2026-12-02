"""Task specifications for single-agent and multi-agent (1..4 seat) Pommerman BenchFlow tasks."""
from __future__ import annotations

import secrets
from typing import Any, Sequence

_MODE_DESC = {
    "ffa": "4-way Free-For-All (full 11x11 observability; last bomber standing wins)",
    "team": "2v2 Team mode (Team 0 = Seats 0 & 2, Team 1 = Seats 1 & 3; 9x9 Fog-of-War)",
    "team_radio": (
        "2v2 TeamRadio mode (Team 0 = Seats 0 & 2, Team 1 = Seats 1 & 3; 9x9 Fog-of-War "
        "+ 2-word teammate radio channel each turn)"
    ),
}


def build_single_spec(
    *,
    task_id: str,
    mode: str = "team",
    seat: int = 0,
    seed: int = 0,
    max_steps: int = 40,
    opponents: Sequence[str] | None = None,
    simulate: bool = False,
    token: str | None = None,
    agent_timeout_s: int = 600,
) -> dict[str, Any]:
    """Build a single-agent in-container referee task spec."""
    if mode not in _MODE_DESC:
        raise ValueError(f"Unsupported mode {mode!r}; expected ffa, team, or team_radio")
    if not (0 <= seat <= 3):
        raise ValueError(f"seat must be in 0..3, got {seat}")

    if opponents is not None:
        if len(opponents) == 4:
            seats = list(opponents)
            seats[seat] = "external"
        elif len(opponents) == 3:
            seats = []
            it = iter(opponents)
            for sid in range(4):
                seats.append("external" if sid == seat else next(it))
        else:
            raise ValueError("opponents must have length 3 or 4")
    else:
        if mode == "ffa":
            seats = ["external" if sid == seat else "random" for sid in range(4)]
        else:
            # Team / TeamRadio: teammate is simple, opponents are random
            teammate = (seat + 2) % 4
            seats = [
                "external" if sid == seat else ("simple" if sid == teammate else "random")
                for sid in range(4)
            ]

    tok = token or secrets.token_hex(16)
    brief = render_brief(mode=mode, seat=seat, seats=seats, max_steps=max_steps, is_multi=False)
    return {
        "schema": "pommerman-env/1",
        "task_id": task_id,
        "match_id": task_id,
        "mode": mode,
        "seed": int(seed),
        "max_steps": int(max_steps),
        "agent_seat": int(seat),
        "seats": seats,
        "seat_labels": [
            (f"agent-seat-{sid}" if sid == seat else s) for sid, s in enumerate(seats)
        ],
        "external_seats": [int(seat)],
        "tokens": {str(seat): tok},
        "config": {
            "simulate": bool(simulate),
            "agent_timeout_s": int(agent_timeout_s),
            "agent_turn_limit": int(max_steps) + 20,
        },
        "brief": brief,
        "briefs": {str(seat): brief},
    }


def build_multi_match_spec(
    *,
    match_id: str,
    mode: str = "ffa",
    seed: int = 0,
    max_steps: int = 60,
    seats: Sequence[str] | None = None,
    external_seats: Sequence[int] | None = None,
    seat_labels: Sequence[str] | None = None,
    step_timeout_s: float = 90.0,
    simulate: bool = False,
    tokens: dict[str, str] | None = None,
    agent_timeout_s: int = 900,
) -> dict[str, Any]:
    """Build an authoritative host-side multi-agent match spec (1 to 4 external seats)."""
    if mode not in _MODE_DESC:
        raise ValueError(f"Unsupported mode {mode!r}; expected ffa, team, or team_radio")

    if seats is None:
        ext = sorted(set(int(s) for s in (external_seats if external_seats is not None else [0, 1, 2, 3])))
        resolved_seats = ["external" if i in ext else "simple" for i in range(4)]
    else:
        resolved_seats = list(seats)
        if len(resolved_seats) != 4:
            raise ValueError(f"Expected 4 seats, got {len(resolved_seats)}")
        if external_seats is not None:
            ext = sorted(set(int(s) for s in external_seats))
        else:
            ext = [i for i, s in enumerate(resolved_seats) if s == "external"]

    if not ext or any(not (0 <= s <= 3) for s in ext):
        raise ValueError(f"external_seats must be non-empty subset of 0..3, got {ext}")

    labels = (
        list(seat_labels)
        if seat_labels is not None
        else [f"seat-{i}" if i in ext else resolved_seats[i] for i in range(4)]
    )
    toks: dict[str, str] = {}
    for sid in ext:
        toks[str(sid)] = (tokens or {}).get(str(sid)) or secrets.token_hex(16)

    briefs = {
        str(sid): render_brief(
            mode=mode,
            seat=sid,
            seats=labels,
            max_steps=max_steps,
            is_multi=len(ext) > 1,
            step_timeout_s=step_timeout_s,
        )
        for sid in ext
    }

    return {
        "schema": "pommerman-env/1",
        "match_id": match_id,
        "task_id": match_id,
        "mode": mode,
        "seed": int(seed),
        "max_steps": int(max_steps),
        "seats": resolved_seats,
        "seat_labels": labels,
        "external_seats": ext,
        "tokens": toks,
        "step_timeout_s": float(step_timeout_s),
        "config": {
            "simulate": bool(simulate),
            "step_timeout_s": float(step_timeout_s),
            "agent_timeout_s": int(agent_timeout_s),
            "agent_turn_limit": int(max_steps) + 20,
        },
        "briefs": briefs,
    }


def build_seat_task_spec(
    match_spec: dict[str, Any],
    seat: int,
    *,
    addr: str,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Build the per-seat BenchFlow task spec pointing at a host rendezvous server."""
    if seat not in match_spec["external_seats"]:
        raise ValueError(f"Seat {seat} is not in match_spec external_seats={match_spec['external_seats']}")
    tid = task_id or f"pommerman-arena-multi-{match_spec['match_id']}-seat-{seat}"
    return {
        "schema": "pommerman-env/1",
        "task_id": tid,
        "match_id": match_spec["match_id"],
        "mode": match_spec["mode"],
        "seed": match_spec["seed"],
        "max_steps": match_spec["max_steps"],
        "agent_seat": int(seat),
        "seat_label": match_spec["seat_labels"][seat],
        "seats": list(match_spec["seat_labels"]),
        "external_seats": list(match_spec["external_seats"]),
        "rendezvous_addr": addr,
        "token": match_spec["tokens"][str(seat)],
        "step_timeout_s": match_spec.get("step_timeout_s", 90.0),
        "config": dict(match_spec.get("config") or {}),
        "brief": (match_spec.get("briefs") or {}).get(str(seat), ""),
    }


def render_brief(
    *,
    mode: str,
    seat: int,
    seats: Sequence[str],
    max_steps: int,
    is_multi: bool,
    step_timeout_s: float | None = None,
) -> str:
    team_line = ""
    if mode in ("team", "team_radio"):
        teammate = (seat + 2) % 4
        team_id = 0 if seat in (0, 2) else 1
        team_line = f"- Your team: **Team {team_id}** (you are Seat {seat}, teammate is Seat {teammate})."
    else:
        team_line = f"- Free-For-All: you are **Seat {seat}**; Seats {[s for s in range(4) if s != seat]} are opponents."

    timeout_line = (
        f"\n- **Step synchronization timeout**: {step_timeout_s:.0f}s per turn (if you do not submit in time, `Stop (0)` is played automatically)."
        if is_multi and step_timeout_s is not None
        else ""
    )
    return (
        f"Mode: **{mode}** — {_MODE_DESC[mode]}\n"
        f"{team_line}\n"
        f"- Horizon: max **{max_steps} steps**.\n"
        f"- Roster: " + ", ".join(f"Seat {i}={s}" for i, s in enumerate(seats)) + timeout_line
    )


def render_instruction(spec: dict[str, Any], *, is_multi: bool = False) -> str:
    """Render harness-agnostic task.md instructions for a referee-backed Pommerman task."""
    seat = int(spec["agent_seat"])
    mode = str(spec["mode"])
    is_radio = mode == "team_radio"
    simulate = bool((spec.get("config") or {}).get("simulate", False))

    radio_hint = (
        " In `team_radio` mode, you can also send 2 teammate radio words (0-7) via `--radio W0 W1`."
        if is_radio
        else ""
    )
    lines = [
        f"You are playing **Seat {seat}** in a live Pommerman match (`{mode}`). "
        "An authoritative referee server holds the game state; you interact strictly through the `pommerman-play` CLI in your shell.",
        "",
        "### Match Brief",
        "",
        spec.get("brief", ""),
        "",
        "### Action Space",
        "",
        "- `0` = Stop",
        "- `1` = Up",
        "- `2` = Down",
        "- `3` = Left",
        "- `4` = Right",
        "- `5` = Lay Bomb",
        "",
        "### How to Play",
        "",
        "1. Inspect your current observation:",
        "   ```bash",
        "   pommerman-play obs",
        "   ```",
        "   (Use `--encoding json` for structured arrays, or `--wait 15` when waiting for other live seats.)",
        f"2. Submit your action for the current step:{radio_hint}",
        "   ```bash",
        "   pommerman-play act <0-5>"
        + (" --radio <0-7> <0-7>" if is_radio else "")
        + ' --thought "short tactical note"',
        "   ```",
        "   Each accepted `act` advances the step (once all live seats submit) and prints your next observation, or `GAME_OVER` when the match finishes.",
        "3. Check match status anytime with `pommerman-play status`.",
    ]
    if simulate:
        lines.append("4. Optional read-only lookahead: `pommerman-play simulate <0-5>` (nothing committed).")

    lines += [
        "",
        "### Rules & Scoring",
        "",
        "- Keep playing until `pommerman-play` prints `GAME_OVER` (or you are eliminated in a multi-agent match, after which the match continues to completion).",
        "- Avoid bomb blasts (`B`, fuse ticks down to 0) and active flames (`*`). Never trap yourself with your own bomb!",
        "- Do NOT attempt to inspect or modify the referee process or state directories.",
        "- Scoring: Win = `1.0`, Tie/Draw = `0.5`, Loss or incomplete/tampered game = `0.0`.",
    ]
    if is_multi:
        lines.append(
            "- This is a live **multi-agent rendezvous match**: other seats may be played concurrently by separate AI models. Act promptly each turn!"
        )
    return "\n".join(lines)

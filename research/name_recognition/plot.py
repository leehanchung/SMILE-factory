"""Render pilot.csv as a standalone 1080x1350 editorial SVG poster.

Usage: python3 plot.py [pilot.csv] [out.svg]

Reads columns name,model,trial,q,grade,prompt. Stdlib only. Every number
on the poster (models, trials, totals, legend counts) is computed from the CSV.
"""

import csv
import sys
from collections import Counter, defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
W, H = 1080, 1350
FONT = "Arial, Helvetica, sans-serif"

CREAM, MINT, MINT_DK = "#FBF6EA", "#DCEFE4", "#9CCFB8"
TEAL, TEAL_MID = "#0B4F51", "#4E9C94"
TERRA, INK, MUTED = "#C4583A", "#142A2B", "#536962"

GRADES = ["Match", "Partial", "Other", "Unsure"]
GRADE_LABEL = {
    "Match": "Match (strict)",
    "Partial": "Partial",
    "Other": "Other",
    "Unsure": "Unsure",
}
QUESTIONS = [("Hanchung Lee", TEAL), ("Han Lee", TERRA)]


def norm_grade(g):
    g = (g or "").strip().lower()
    for name in GRADES:
        if g == name.lower():
            return name
    raise ValueError(f"Invalid grade {g!r}")


def which_question(row):
    return ["Who is Hanchung Lee?", "Who is Han Lee?"].index(row["q"])


def load(path):
    cells = defaultdict(list)
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                trial = int(row.get("trial") or 0)
            except ValueError:
                trial = 0
            cells[(row["name"].strip(), which_question(row))].append(
                (trial, norm_grade(row.get("grade")))
            )
    models = sorted({m for m, _ in cells})
    for k in cells:
        cells[k].sort()
    if len(models) != 12 or any(
        [t for t, _ in cells[m, i]] != [1, 2, 3] for m in models for i in range(2)
    ):
        raise ValueError("Expected 12 models with three trials per question")
    return models, cells


def t(x, y, s, size, fill, weight="normal", anchor="start", spacing=None, extra=""):
    sp = f' letter-spacing="{spacing}"' if spacing else ""
    return (
        f'<text x="{x}" y="{y}" font-family="{FONT}" font-size="{size}" font-weight="{weight}" '
        f'fill="{fill}" text-anchor="{anchor}"{sp}{extra}>{escape(str(s))}</text>'
    )


def marker(grade, cx, cy):
    """Distinct symbol per grade."""
    if grade == "Match":
        return (
            f'<circle cx="{cx}" cy="{cy}" r="15" fill="{TEAL}"/>'
            f'<path d="M{cx - 6} {cy + 0.5} l4.5 4.5 l8 -9.5" fill="none" stroke="{CREAM}" '
            f'stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"/>'
        )
    if grade == "Partial":
        return (
            f'<path d="M{cx} {cy - 17} L{cx + 17} {cy} L{cx} {cy + 17} L{cx - 17} {cy} Z" fill="{TEAL_MID}" '
            f'stroke="{TEAL}" stroke-width="2"/>'
            f'<path d="M{cx} {cy - 17} L{cx - 17} {cy} L{cx} {cy + 17} Z" fill="{TEAL}"/>'
        )
    if grade == "Other":
        return (
            f'<rect x="{cx - 13}" y="{cy - 13}" width="26" height="26" rx="4" fill="{TERRA}" '
            f'transform="rotate(0 {cx} {cy})"/>'
            f'<path d="M{cx - 5} {cy - 5} L{cx + 5} {cy + 5} M{cx + 5} {cy - 5} L{cx - 5} {cy + 5}" stroke="{CREAM}" '
            f'stroke-width="3" stroke-linecap="round"/>'
        )
    return (
        f'<path d="M{cx} {cy - 16} L{cx + 16} {cy + 13} L{cx - 16} {cy + 13} Z" fill="{CREAM}" stroke="{MUTED}" '
        f'stroke-width="2.6" stroke-linejoin="round"/>'
        f'<circle cx="{cx}" cy="{cy + 4}" r="2.4" fill="{MUTED}"/>'
    )


def build(models, cells):
    n_trials = max((len(v) for v in cells.values()), default=3)
    totals = [Counter(), Counter()]
    per_q_trials = [0, 0]
    strict = {}
    for (m, q), v in cells.items():
        strict[(m, q)] = sum(1 for _, g in v if g == "Match")
        per_q_trials[q] += len(v)
        totals[q].update(g for _, g in v)
    grand = Counter(totals[0]) + Counter(totals[1])
    n_total = sum(per_q_trials)
    models = sorted(
        models,
        key=lambda m: (
            -(strict.get((m, 0), 0) + strict.get((m, 1), 0)),
            -strict.get((m, 0), 0),
            m.lower(),
        ),
    )

    o = [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" '
            f'aria-label="Name recognition CLI pilot">'
        ),
        "<title>Who is Hanchung Lee? Who is Han Lee? CLI pilot</title>",
        f'<rect width="{W}" height="{H}" fill="#FFFFFF"/>',
        f'<rect width="{W}" height="{H}" fill="{CREAM}"/>',
        f'<circle cx="{W - 40}" cy="-10" r="230" fill="{MINT}"/>',
        f'<rect x="0" y="0" width="22" height="{H}" fill="{TEAL}"/>',
        f'<rect x="0" y="0" width="22" height="150" fill="{TERRA}"/>',
    ]

    L = 70
    # Title block
    o.append(t(L, 84, "NAME RECOGNITION  /  CLI PILOT", 20, TERRA, "bold", spacing=3.5))
    o.append(
        f'<text x="{L}" y="176" font-family="{FONT}" font-size="78" font-weight="bold" fill="{INK}">'
        f'Who is <tspan fill="{TEAL}">Hanchung Lee</tspan>?</text>'
    )
    o.append(
        f'<text x="{L}" y="260" font-family="{FONT}" font-size="78" font-weight="bold" fill="{INK}">'
        f'…or just <tspan fill="{TERRA}">Han Lee</tspan>?</text>'
    )
    o.append(
        t(
            L,
            308,
            f"{len(models)} models  ·  2 questions  ·  {n_trials} trials each  ·  {n_total} graded answers",
            23,
            INK,
        )
    )
    # Caveat pill
    pill = "CLI pilot. No web calls observed. Account context possible."
    pw = int(len(pill) * 10.6) + 40
    o.append(f'<rect x="{L}" y="328" width="{pw}" height="40" rx="20" fill="{MINT}"/>')
    o.append(t(L + 20, 354, pill, 18, TEAL, "bold"))

    # KPI cards
    ky, kh, gap = 396, 100, 18
    cw = (W - L - 60 - 2 * gap) / 3
    cards = [
        (INK, CREAM, f"{n_total}", "answers graded", MINT_DK),
        (
            TEAL,
            CREAM,
            f"{totals[0]['Match']}/{per_q_trials[0]}",
            "strict matches · Hanchung Lee",
            MINT,
        ),
        (
            TERRA,
            CREAM,
            f"{totals[1]['Match']}/{per_q_trials[1]}",
            "strict matches · Han Lee",
            "#F6D9CD",
        ),
    ]
    for i, (bg, fg, big, small, sub) in enumerate(cards):
        x = L + i * (cw + gap)
        o.append(
            f'<rect x="{x:.1f}" y="{ky}" width="{cw:.1f}" height="{kh}" rx="14" fill="{bg}"/>'
        )
        o.append(t(f"{x + 22:.1f}", ky + 56, big, 46, fg, "bold"))
        o.append(t(f"{x + 22:.1f}", ky + 83, small, 15.5, sub, "bold"))

    # Grid geometry
    cA, cB = 508, 800
    hy = 556
    o.append(t(cA, hy, "Hanchung Lee", 26, TEAL, "bold", "middle"))
    o.append(t(cB, hy, "Han Lee", 26, TERRA, "bold", "middle"))
    o.append(
        f'<rect x="{cA - 70}" y="{hy + 10}" width="140" height="5" rx="2.5" fill="{TEAL}"/>'
    )
    o.append(
        f'<rect x="{cB - 70}" y="{hy + 10}" width="140" height="5" rx="2.5" fill="{TERRA}"/>'
    )
    o.append(t(L, hy, "MODEL", 15, MUTED, "bold", spacing=3))
    o.append(t(L, hy + 22, "ranked by strict matches", 14, MUTED))

    top = hy + 36
    bottom = 1196
    row_h = min(58.0, (bottom - top) / max(1, len(models)))
    pitch = 46
    for i, m in enumerate(models):
        y0 = top + i * row_h
        cy = y0 + row_h / 2
        if i % 2 == 0:
            o.append(
                f'<rect x="{L - 18}" y="{y0 + 2:.1f}" width="{W - L - 42}" height="{row_h - 4:.1f}" rx="12" fill="{MINT}" opacity="0.55"/>'
            )
        size = 22 if len(m) <= 20 else max(14, 22 - (len(m) - 20) * 0.7)
        o.append(t(L, f"{cy + 7:.1f}", m, f"{size:.1f}", INK, "bold"))
        for q, (_, col) in enumerate(QUESTIONS):
            cx0 = (cA, cB)[q]
            trials = cells.get((m, q), [])
            for k in range(n_trials):
                cx = cx0 + (k - (n_trials - 1) / 2) * pitch
                if k < len(trials):
                    o.append(marker(trials[k][1], cx, cy))
                else:
                    o.append(
                        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="4" fill="{MUTED}" opacity="0.5"/>'
                    )
            s = strict.get((m, q), 0)
            nt = len(trials)
            hot = s > 0
            o.append(
                f'<text x="{cx0 + (n_trials - 1) / 2 * pitch + 34:.1f}" y="{cy + 9:.1f}" font-family="{FONT}" '
                f'font-size="26" font-weight="bold" fill="{col if hot else MUTED}" '
                f'opacity="1">{s}<tspan font-size="19" font-weight="normal" '
                f'fill="{MUTED}">/{nt}</tspan></text>'
            )

    # Legend
    ly = 1236
    o.append(
        f'<line x1="{L}" y1="{ly - 26}" x2="{W - 60}" y2="{ly - 26}" stroke="{TEAL}" stroke-width="2"/>'
    )
    o.append(t(L, ly + 4, "ONE MARK = ONE TRIAL", 14, MUTED, "bold", spacing=2.5))
    lw = (W - L - 60) / 4
    for i, g in enumerate(GRADES):
        x = L + i * lw
        o.append(marker(g, x + 16, ly + 46))
        o.append(t(f"{x + 42:.1f}", ly + 44, GRADE_LABEL[g], 18, INK, "bold"))
        o.append(t(f"{x + 42:.1f}", ly + 66, f"{grand[g]} of {n_total}", 15, MUTED))
    o.append(
        t(
            L,
            H - 26,
            "Source · pilot.csv     /     A strict match identifies the writer through a distinctive detail.",
            13,
            MUTED,
        )
    )
    o.append("</svg>")
    return "\n".join(o)


def main():
    csv_path = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "pilot.csv"
    out_path = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE / "pilot.svg"
    models, cells = load(csv_path)
    out_path.write_text(build(models, cells) + "\n", encoding="utf-8")
    print(
        f"wrote {out_path} ({len(models)} models, {sum(len(v) for v in cells.values())} trials)"
    )


if __name__ == "__main__":
    main()

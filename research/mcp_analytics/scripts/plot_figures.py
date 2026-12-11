#!/usr/bin/env python3
"""Generate publication-grade Distill-style figures directly from summary.json + raw logs.

Zero hand-copied numbers: every bar, error bar, point, and annotation is read
directly from `results/summary.json` (and raw Regime B session contexts for PCA).
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

# Distill-inspired clean aesthetic: muted palette, crisp typography, no chartjunk.
PALETTE = {
    "baseline": "#64748b",     # slate
    "analytics": "#2563eb",    # royal blue
    "accent": "#d97706",       # amber
    "good": "#059669",         # emerald
    "bad": "#dc2626",          # crimson
    "muted": "#94a3b8",        # light slate
    "bg": "#ffffff",
    "grid": "#e2e8f0",
    "text": "#0f172a",
    "subtext": "#475569",
}

INTENT_COLORS = {
    "revenue_audit": "#2563eb",
    "incident_triage": "#dc2626",
    "customer_renewal_risk": "#059669",
}

INTENT_LABELS = {
    "revenue_audit": "Revenue Audit",
    "incident_triage": "Incident Triage",
    "customer_renewal_risk": "Customer Renewal Risk",
}


def _style_ax(ax: plt.Axes) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#cbd5e1")
    ax.spines["bottom"].set_color("#cbd5e1")
    ax.tick_params(colors=PALETTE["subtext"], labelsize=9.5)
    ax.set_facecolor(PALETTE["bg"])


def fig1_instrumentation_tax(summary: dict[str, Any], out_path: Path) -> None:
    """Multi-panel chart showing paired instrumentation tax (Baseline vs. Analytics) with 95% CIs."""
    tax = summary["instrumentation_tax"]
    tk = tax.get("tokens")
    has_tokens = isinstance(tk, dict) and bool(tk)

    panels: list[tuple[str, float, float, str, str, str]] = []
    if has_tokens:
        base_tok = float(tk.get("baseline_mean") or 0.0)
        ana_tok = float(tk.get("analytics_mean") or 0.0)
        td = tk["paired_diff"]
        tok_delta_str = (
            f"{(td['mean_diff'] / base_tok * 100):+.1f}%"
            if base_tok > 0
            else f"{td['mean_diff'] / 1000.0:+.1f}k"
        )
        panels.append(
            (
                "Total Tokens / Trial",
                base_tok / 1000.0,
                ana_tok / 1000.0,
                tok_delta_str,
                "k tokens",
                f"95% CI: [{td['ci95_low']/1000:+.1f}k, {td['ci95_high']/1000:+.1f}k]",
            )
        )

        base_out = float(tk.get("output_tokens_baseline_mean") or 0.0)
        ana_out = float(tk.get("output_tokens_analytics_mean") or 0.0)
        od = tk["output_tokens_paired_diff"]
        out_delta_str = (
            f"{(od['mean_diff'] / base_out * 100):+.1f}%"
            if base_out > 0
            else f"{od['mean_diff']:+.0f}"
        )
        panels.append(
            (
                "Output Tokens / Trial",
                base_out,
                ana_out,
                out_delta_str,
                "tokens",
                f"95% CI: [{od['ci95_low']:+.0f}, {od['ci95_high']:+.0f}]",
            )
        )

    panels.extend(
        [
            (
                "MCP Calls / Trial",
                tax["total_mcp_calls"]["baseline_mean"],
                tax["total_mcp_calls"]["analytics_mean"],
                f"{tax['total_mcp_calls']['paired_diff']['mean_diff']:+.2f}",
                "calls",
                f"Domain calls: {tax['domain_mcp_calls']['paired_diff']['mean_diff']:+.2f}",
            ),
            (
                "Execution Time / Trial",
                tax["exec_sec"]["baseline_mean"],
                tax["exec_sec"]["analytics_mean"],
                f"{tax['exec_sec']['paired_diff']['mean_diff']:+.1f}s",
                "seconds",
                f"95% CI: [{tax['exec_sec']['paired_diff']['ci95_low']:+.1f}s, {tax['exec_sec']['paired_diff']['ci95_high']:+.1f}s]",
            ),
        ]
    )

    n_panels = len(panels)
    fig, axes_raw = plt.subplots(1, n_panels, figsize=(3.4 * n_panels, 3.8), dpi=200)
    axes = list(np.atleast_1d(axes_raw))
    fig.patch.set_facecolor(PALETTE["bg"])

    for ax, (title, b_val, a_val, delta_str, unit, subtitle) in zip(axes, panels):
        _style_ax(ax)
        bars = ax.bar(
            ["Baseline", "Analytics"],
            [b_val, a_val],
            color=[PALETTE["baseline"], PALETTE["analytics"]],
            width=0.52,
            zorder=3,
        )
        ax.grid(axis="y", color=PALETTE["grid"], linestyle="--", linewidth=0.8, zorder=0)
        ymax = max(b_val, a_val, 1e-6) * 1.32
        ax.set_ylim(0, ymax)
        ax.set_title(title, fontsize=10.5, fontweight="bold", color=PALETTE["text"], pad=10)
        ax.set_ylabel(unit, fontsize=8.5, color=PALETTE["subtext"])

        for bar, val in zip(bars, [b_val, a_val]):
            lbl = f"{val:.1f}" if val < 100 else f"{val:,.0f}"
            ax.text(
                bar.get_x() + bar.get_width() / 2,
                val + ymax * 0.03,
                lbl,
                ha="center",
                va="bottom",
                fontsize=9.5,
                fontweight="bold",
                color=PALETTE["text"],
            )

        # Delta callout badge
        ax.text(
            0.5,
            0.89,
            delta_str,
            transform=ax.transAxes,
            ha="center",
            va="center",
            fontsize=9.5,
            fontweight="bold",
            color=PALETTE["accent"],
            bbox={"boxstyle": "round,pad=0.25", "facecolor": "#fef3c7", "edgecolor": "#f59e0b", "lw": 0.8},
        )
        ax.set_xlabel(subtitle, fontsize=8.0, color=PALETTE["subtext"], labelpad=6)

    b_pass_pct = tax["baseline_pass_rate"] * 100.0
    a_pass_pct = tax["analytics_pass_rate"] * 100.0
    tok_note = "" if has_tokens else " (token telemetry unavailable)"
    fig.suptitle(
        f"Figure 1 · Instrumentation Tax: Pass Rate {a_pass_pct:.1f}% vs. {b_pass_pct:.1f}%{tok_note}",
        fontsize=11.5,
        fontweight="bold",
        color=PALETTE["text"],
        y=1.02,
    )
    plt.tight_layout()
    fig.savefig(out_path, bbox_inches="tight", dpi=200)
    plt.close(fig)


def fig2_signal_quality_asymmetry(summary: dict[str, Any], out_path: Path) -> None:
    """Horizontal bar chart contrasting schema-required primitives vs voluntary virtual tools."""
    sig = summary["signal_quality"]
    rid = sig["run_id"]
    ctx = sig["context"]
    gm = sig["get_more_tools"]
    fb = sig["feedback"]

    labels = [
        "run_id valid\n(schema-required)",
        "context non-boilerplate\n(schema-required)",
        "get_more_tools\nPrecision",
        f"get_more_tools\nRecall ({gm['tp']}/{gm['tp'] + gm['fn']})",
        "feedback\nPrecision",
        f"feedback\nRecall ({fb['tp']}/{fb['tp'] + fb['fn']})",
    ]
    vals = [
        rid["valid_rate"] * 100,
        ctx["non_boilerplate_rate"] * 100,
        gm["precision"] * 100,
        gm["recall"] * 100,
        fb["precision"] * 100,
        fb["recall"] * 100,
    ]
    cis = [
        [rid["valid_rate_ci95"][0] * 100, rid["valid_rate_ci95"][1] * 100],
        [ctx["non_boilerplate_ci95"][0] * 100, ctx["non_boilerplate_ci95"][1] * 100],
        [gm["precision_ci95"][0] * 100, gm["precision_ci95"][1] * 100],
        [gm["recall_ci95"][0] * 100, gm["recall_ci95"][1] * 100],
        [fb["precision_ci95"][0] * 100, fb["precision_ci95"][1] * 100],
        [fb["recall_ci95"][0] * 100, fb["recall_ci95"][1] * 100],
    ]
    colors = [
        PALETTE["good"],
        PALETTE["good"],
        PALETTE["analytics"],
        PALETTE["accent"],
        PALETTE["analytics"],
        PALETTE["bad"],
    ]

    fig, ax = plt.subplots(figsize=(9.5, 4.4), dpi=200)
    fig.patch.set_facecolor(PALETTE["bg"])
    _style_ax(ax)

    y = np.arange(len(labels))[::-1]
    err_low = [max(0.0, v - ci[0]) for v, ci in zip(vals, cis)]
    err_high = [max(0.0, ci[1] - v) for v, ci in zip(vals, cis)]

    ax.barh(y, vals, color=colors, height=0.58, zorder=3, alpha=0.92)
    ax.errorbar(
        vals,
        y,
        xerr=[err_low, err_high],
        fmt="none",
        ecolor=PALETTE["text"],
        elinewidth=1.2,
        capsize=3.5,
        zorder=4,
    )
    ax.grid(axis="x", color=PALETTE["grid"], linestyle="--", linewidth=0.8, zorder=0)
    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=9.2, color=PALETTE["text"])
    ax.set_xlim(0, 146)
    ax.set_xticks([0, 20, 40, 60, 80, 100])
    ax.set_xlabel("Rate (%) with 95% Wilson Confidence Intervals", fontsize=9.5, color=PALETTE["subtext"])

    for yi, v, ci in zip(y, vals, cis):
        ax.text(
            ci[1] + 2.2,
            yi,
            f"{v:.1f}%",
            va="center",
            ha="left",
            fontsize=9.3,
            fontweight="bold",
            color=PALETTE["text"],
        )

    # Subtle divider between schema-required and voluntary virtual tools
    ax.axhline(3.5, color="#cbd5e1", linestyle=":", linewidth=1.2)
    ax.text(
        144,
        4.5,
        "Schema-required\narguments",
        ha="right",
        va="center",
        fontsize=8.5,
        color=PALETTE["good"],
        fontweight="bold",
        bbox={"boxstyle": "round,pad=0.3", "facecolor": "#ecfdf5", "edgecolor": "#a7f3d0", "lw": 0.8},
    )
    ax.text(
        144,
        1.5,
        "Voluntary\nvirtual tools",
        ha="right",
        va="center",
        fontsize=8.5,
        color=PALETTE["subtext"],
        fontweight="bold",
        bbox={"boxstyle": "round,pad=0.3", "facecolor": "#f8fafc", "edgecolor": "#cbd5e1", "lw": 0.8},
    )

    ax.set_title(
        "Figure 2 · The Compliance Asymmetry: Schema-Required Arguments vs. Voluntary Virtual Tools",
        fontsize=11.0,
        fontweight="bold",
        color=PALETTE["text"],
        pad=12,
    )
    plt.tight_layout()
    fig.savefig(out_path, bbox_inches="tight", dpi=200)
    plt.close(fig)


def fig3_blind_fault_detection(summary: dict[str, Any], out_path: Path) -> None:
    """Grouped bar chart showing detection rate by fault type across 3 telemetry layers."""
    blind = summary["blind_reconstruction"]
    fb_bd = blind.get("fault_profile_breakdown", {})
    ranked = {r["tool"]: r for r in blind.get("broken_tool_ranking", [])}

    faults = [
        ("list_invoices_case_bug", "Explicit HTTP 422\n(list_invoices)", "list_invoices"),
        ("list_deployments_empty_prefix", "Silent Empty List\n(list_deployments)", "list_deployments"),
        ("get_ticket_redacted_root_cause", "Silent Redacted Field\n(get_ticket)", "get_ticket"),
    ]

    voluntary_fb = []
    passive_err_empty = []
    fallback_ctx = []
    for key, _, tool in faults:
        info = fb_bd.get(key, {})
        n = max(1, info.get("n_trials", 1))
        voluntary_fb.append(info.get("feedback_called", 0) / n * 100)
        # Passive signal: whether error_rate or empty_rate > 0 on that tool
        r = ranked.get(tool, {})
        passive_signal = (r.get("error_rate", 0) + r.get("empty_rate", 0)) > 0
        passive_err_empty.append(100.0 if passive_signal else 0.0)
        fallback_ctx.append(info.get("fallback_to_search_trials", 0) / n * 100)

    x = np.arange(len(faults))
    w = 0.25

    fig, ax = plt.subplots(figsize=(9.5, 4.2), dpi=200)
    fig.patch.set_facecolor(PALETTE["bg"])
    _style_ax(ax)

    b1 = ax.bar(x - w, voluntary_fb, w, label="Layer 1: Voluntary feedback() recall", color=PALETTE["bad"], zorder=3)
    b2 = ax.bar(x, passive_err_empty, w, label="Layer 2: Passive error/empty/retry signal", color=PALETTE["accent"], zorder=3)
    b3 = ax.bar(x + w, fallback_ctx, w, label="Layer 3: Fallback-bigram context mining", color=PALETTE["good"], zorder=3)

    ax.grid(axis="y", color=PALETTE["grid"], linestyle="--", linewidth=0.8, zorder=0)
    ax.set_xticks(x)
    ax.set_xticklabels([f[1] for f in faults], fontsize=9.5, color=PALETTE["text"])
    ax.set_ylim(0, 128)
    ax.set_ylabel("Detection / Trigger Rate (%)", fontsize=9.5, color=PALETTE["subtext"])

    for bars in (b1, b2, b3):
        for bar in bars:
            h = bar.get_height()
            ax.text(
                bar.get_x() + bar.get_width() / 2,
                h + 2.5,
                f"{h:.0f}%",
                ha="center",
                va="bottom",
                fontsize=8.8,
                fontweight="bold",
                color=PALETTE["text"],
            )

    gt_info = fb_bd.get("get_ticket_redacted_root_cause", {})
    gt_n = gt_info.get("n_trials", 0)
    gt_fb = gt_info.get("fallback_to_search_trials", 0)
    if gt_n > 0 and gt_fb > 0:
        gt_pct = gt_fb / gt_n * 100.0
        ax.annotate(
            f"Caught {gt_fb}/{gt_n} by\nget_ticket -> search_records\nfallback context strings",
            xy=(2 + w, gt_pct),
            xytext=(1.15, min(115, gt_pct + 13)),
            fontsize=8.3,
            color=PALETTE["good"],
            fontweight="bold",
            arrowprops={"arrowstyle": "->", "color": PALETTE["good"], "lw": 1.2},
        )

    ax.legend(frameon=False, loc="lower center", bbox_to_anchor=(0.5, 1.01), ncol=3, fontsize=8.4)
    ax.set_title(
        "Figure 3 · Three Regimes of Tool Failure: Voluntary feedback() vs. Passive Telemetry vs. Fallback Context Mining",
        fontsize=10.5,
        fontweight="bold",
        color=PALETTE["text"],
        pad=28,
    )
    plt.tight_layout()
    fig.savefig(out_path, bbox_inches="tight", dpi=200)
    plt.close(fig)


def fig4_intent_clustering(
    summary: dict[str, Any],
    regime_b_docs: list[str],
    regime_b_intents: list[str],
    out_path: Path,
) -> None:
    """2D SVD projection of server-only Regime B `context` TF-IDF vectors."""
    from mcp_analytics.metrics import _tfidf_vectors

    if len(regime_b_docs) < 3:
        return

    vecs = _tfidf_vectors(regime_b_docs)
    vocab = sorted({tok for v in vecs for tok in v})
    idx = {tok: i for i, tok in enumerate(vocab)}
    mat = np.zeros((len(vecs), len(vocab)), dtype=float)
    for r, v in enumerate(vecs):
        for tok, w in v.items():
            mat[r, idx[tok]] = w

    # Center and project onto top-2 principal components via SVD
    centered = mat - mat.mean(axis=0, keepdims=True)
    u, s, _ = np.linalg.svd(centered, full_matrices=False)
    coords = u[:, :2] * s[:2]
    var_explained = (s[:2] ** 2) / max(1e-12, float(np.sum(s ** 2))) * 100.0

    ic = summary["blind_reconstruction"]["regime_b_intent_clustering"]

    fig, ax = plt.subplots(figsize=(8.6, 4.8), dpi=200)
    fig.patch.set_facecolor(PALETTE["bg"])
    _style_ax(ax)
    ax.grid(True, color=PALETTE["grid"], linestyle="--", linewidth=0.7, zorder=0)

    for intent in ("revenue_audit", "incident_triage", "customer_renewal_risk"):
        pts = [i for i, lbl in enumerate(regime_b_intents) if lbl == intent]
        if not pts:
            continue
        ax.scatter(
            coords[pts, 0],
            coords[pts, 1],
            s=85,
            color=INTENT_COLORS[intent],
            label=f"{INTENT_LABELS[intent]} (n={len(pts)})",
            edgecolors="#ffffff",
            linewidths=1.0,
            alpha=0.9,
            zorder=4,
        )
        # Cluster centroid ring
        cx, cy = float(np.mean(coords[pts, 0])), float(np.mean(coords[pts, 1]))
        ax.scatter([cx], [cy], s=220, facecolors="none", edgecolors=INTENT_COLORS[intent], linewidths=1.8, linestyle="--", zorder=3)

    ax.set_xlabel(f"TF-IDF PC1 ({var_explained[0]:.1f}% variance)", fontsize=9.5, color=PALETTE["subtext"])
    ax.set_ylabel(f"TF-IDF PC2 ({var_explained[1]:.1f}% variance)", fontsize=9.5, color=PALETTE["subtext"])
    ax.legend(frameon=True, facecolor="#f8fafc", edgecolor="#cbd5e1", fontsize=9.0, loc="best")

    badge = (
        f"Server-only blind clustering (k=3)\n"
        f"ARI = {ic['ari']:.3f}  (chance = {ic['chance_ari_mean']:.3f})\n"
        f"NMI = {ic['nmi']:.3f}"
    )
    ax.text(
        0.02,
        0.04,
        badge,
        transform=ax.transAxes,
        fontsize=8.8,
        color=PALETTE["text"],
        bbox={"boxstyle": "round,pad=0.4", "facecolor": "#f8fafc", "edgecolor": "#94a3b8", "lw": 0.9},
    )

    ax.set_title(
        "Figure 4 · Blind Intent Reconstruction: 2D Projection of Server-Only `context` Strings (Regime B)",
        fontsize=10.5,
        fontweight="bold",
        color=PALETTE["text"],
        pad=12,
    )
    plt.tight_layout()
    fig.savefig(out_path, bbox_inches="tight", dpi=200)
    plt.close(fig)


def generate_all_figures(
    summary: dict[str, Any],
    regime_b_docs: list[str],
    regime_b_intents: list[str],
    figures_dir: Path,
) -> list[Path]:
    figures_dir.mkdir(parents=True, exist_ok=True)
    paths = [
        figures_dir / "fig1_instrumentation_tax.png",
        figures_dir / "fig2_signal_quality_asymmetry.png",
        figures_dir / "fig3_blind_fault_detection.png",
        figures_dir / "fig4_intent_clustering.png",
    ]
    fig1_instrumentation_tax(summary, paths[0])
    fig2_signal_quality_asymmetry(summary, paths[1])
    fig3_blind_fault_detection(summary, paths[2])
    fig4_intent_clustering(summary, regime_b_docs, regime_b_intents, paths[3])
    return paths

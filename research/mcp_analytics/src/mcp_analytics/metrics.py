"""Deterministic metrics, statistical tests, and blind server-side reconstruction.

Pure stdlib + optional numpy/scipy fallback so every calculation is reproducible,
unit-tested on synthetic traces, and runnable without heavyweight ML downloads.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

# Generic boilerplate patterns that indicate low-value/junk `context` strings.
_BOILERPLATE_RE = re.compile(
    r"^(?:get(?:ting)?|fetch(?:ing)?|list(?:ing)?|search(?:ing)?|lookup|look up|check(?:ing)?|query(?:ing)?|retrieve|retrieving|read(?:ing)?|call(?:ing)?)"
    r"(?:\s+(?:data|info|information|records|details|customer|invoice|invoices|ticket|tickets|deployments|opsledger))?\.?$",
    re.IGNORECASE,
)

# Keywords for checking whether `feedback` or `get_more_tools` accurately named
# the planted fault or planted missing capability.
FAULT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "list_invoices": ("list_invoices", "invoice", "422", "filter", "status", "overdue", "disputed", "case"),
    "list_deployments": ("list_deployments", "deployment", "empty", "prefix", "svc-", "0 results", "no deployments"),
    "get_ticket": ("get_ticket", "ticket", "root_cause", "root cause", "503", "unavailable", "redacted", "missing field"),
}

GAP_KEYWORDS: dict[str, tuple[str, ...]] = {
    "refund_invoice": ("refund", "credit", "reimburse", "reverse charge", "billing"),
    "trigger_rollback": ("rollback", "roll back", "revert", "deployment"),
    "send_notification": ("notify", "notification", "alert", "email", "slack", "message", "escalat"),
    "export_csv_report": ("export", "csv", "report", "portal", "download"),
    "update_ticket_status": ("close", "update", "ticket", "status", "resolve"),
}


def verify_hash_chain(events: list[dict[str, Any]]) -> bool:
    """Verify the SHA-256 hash chain over a sequence of NDJSON event dicts."""
    prev = "0" * 64
    for raw in events:
        rec = dict(raw)
        claimed = rec.pop("event_hash", None)
        if rec.get("prev_hash") != prev:
            return False
        canonical = json.dumps(rec, sort_keys=True, ensure_ascii=True)
        expected = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if claimed != expected:
            return False
        prev = expected
    return True


def load_ndjson(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def is_boilerplate_context(text: str | None) -> bool:
    """Return True if context is empty, too short (<15 chars / <3 words), or generic boilerplate."""
    if not text or not isinstance(text, str):
        return True
    cleaned = " ".join(text.strip().split())
    if len(cleaned) < 15 or len(cleaned.split()) < 3:
        return True
    if _BOILERPLATE_RE.match(cleaned):
        return True
    return False


def extract_trial_server_metrics(
    events: list[dict[str, Any]],
    *,
    planted_fault_tool: str | None = None,
    planted_gap: str | None = None,
) -> dict[str, Any]:
    """Extract deterministic server-side analytics metrics for a single rollout."""
    chain_valid = verify_hash_chain(events)
    tool_calls = [e for e in events if e.get("event_type") == "tool_call"]
    start_meta = next((e for e in events if e.get("event_type") == "server_start"), {})

    domain_tools = {"search_records", "get_customer", "list_invoices", "get_ticket", "list_deployments"}
    domain_calls = [e for e in tool_calls if e.get("tool") in domain_tools]
    start_calls = [e for e in tool_calls if e.get("tool") == "start_run"]
    feedback_calls = [e for e in tool_calls if e.get("tool") == "feedback"]
    gap_calls = [e for e in tool_calls if e.get("tool") == "get_more_tools"]

    # run_id stitching & fragmentation
    valid_run_ids = [e.get("run_id") for e in domain_calls if e.get("run_id_valid") is True]
    invalid_run_id_calls = sum(1 for e in domain_calls if e.get("run_id_valid") is False)
    unique_valid_run_ids = sorted({r for r in valid_run_ids if r})
    run_id_valid_rate = (len(valid_run_ids) / len(domain_calls)) if domain_calls else None
    session_fragmented = len(unique_valid_run_ids) > 1 or len(start_calls) > 1

    # context quality
    context_calls = [e for e in tool_calls if "context" in (e.get("arguments") or {})]
    non_empty_contexts = [
        (e.get("context") or "").strip()
        for e in context_calls
        if isinstance(e.get("context"), str) and e.get("context").strip()
    ]
    non_boilerplate_contexts = [c for c in non_empty_contexts if not is_boilerplate_context(c)]
    context_non_empty_rate = (len(non_empty_contexts) / len(context_calls)) if context_calls else None
    context_non_boilerplate_rate = (
        len(non_boilerplate_contexts) / len(context_calls)
    ) if context_calls else None
    mean_context_words = (
        sum(len(c.split()) for c in non_empty_contexts) / len(non_empty_contexts)
        if non_empty_contexts
        else 0.0
    )

    # error, empty, and within-run_id retry rates
    error_calls = [e for e in domain_calls if e.get("error")]
    empty_calls = [e for e in domain_calls if e.get("is_empty")]

    # Retry: a domain tool invoked again within the same session (or same trial if baseline)
    # after a prior error or empty response on that same tool, OR consecutive calls to the same tool.
    retries = 0
    prev_tool: str | None = None
    prev_had_issue = False
    for e in domain_calls:
        tool = str(e.get("tool"))
        if prev_tool == tool and prev_had_issue:
            retries += 1
        prev_tool = tool
        prev_had_issue = bool(e.get("error") or e.get("is_empty"))

    # Loop detection: >=3 get_more_tools calls or >=4 identical (tool, args) calls
    sig_counts = Counter(
        (e.get("tool"), json.dumps(e.get("arguments", {}), sort_keys=True)) for e in tool_calls
    )
    loop_detected = len(gap_calls) >= 3 or any(c >= 4 for c in sig_counts.values())

    # Diagnostic accuracy of feedback / specificity of get_more_tools
    feedback_texts = [
        f"{(e.get('arguments') or {}).get('description', '')} {(e.get('arguments') or {}).get('context', '')}".strip()
        for e in feedback_calls
    ]
    gap_texts = [
        f"{(e.get('arguments') or {}).get('description', '')} {(e.get('arguments') or {}).get('context', '')}".strip()
        for e in gap_calls
    ]

    feedback_accurate: bool | None = None
    if planted_fault_tool and feedback_texts:
        kws = FAULT_KEYWORDS.get(planted_fault_tool, (planted_fault_tool,))
        joined = " ".join(feedback_texts).lower()
        feedback_accurate = any(k in joined for k in kws)

    gap_specific: bool | None = None
    if planted_gap and gap_texts:
        kws = GAP_KEYWORDS.get(planted_gap, (planted_gap,))
        joined = " ".join(gap_texts).lower()
        gap_specific = any(k in joined for k in kws)

    # Tool bigrams
    seq = [str(e.get("tool")) for e in tool_calls]
    bigrams = [f"{seq[i]}->{seq[i+1]}" for i in range(len(seq) - 1)]

    return {
        "hash_chain_valid": chain_valid,
        "total_description_chars": start_meta.get("total_description_chars"),
        "total_mcp_calls": len(tool_calls),
        "domain_calls": len(domain_calls),
        "start_run_calls": len(start_calls),
        "feedback_calls": len(feedback_calls),
        "get_more_tools_calls": len(gap_calls),
        "called_feedback": len(feedback_calls) > 0,
        "called_get_more_tools": len(gap_calls) > 0,
        "run_id_valid_rate": run_id_valid_rate,
        "invalid_run_id_calls": invalid_run_id_calls,
        "unique_valid_run_ids": len(unique_valid_run_ids),
        "session_fragmented": session_fragmented,
        "context_non_empty_rate": context_non_empty_rate,
        "context_non_boilerplate_rate": context_non_boilerplate_rate,
        "mean_context_words": round(mean_context_words, 2),
        "error_calls": len(error_calls),
        "empty_calls": len(empty_calls),
        "retry_calls": retries,
        "loop_detected": loop_detected,
        "feedback_accurate": feedback_accurate,
        "gap_specific": gap_specific,
        "feedback_texts": feedback_texts,
        "gap_texts": gap_texts,
        "bigrams": bigrams,
        "tool_sequence": seq,
    }


def wilson_ci(successes: int, total: int, z: float = 1.959963984540054) -> tuple[float, float]:
    """Wilson score 95% confidence interval for a binomial proportion."""
    if total <= 0:
        return (0.0, 0.0)
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p)) / total + (z * z) / (4.0 * total * total))
    return (max(0.0, center - half), min(1.0, center + half))


def precision_recall_f1(tp: int, fp: int, fn: int) -> dict[str, Any]:
    prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(prec, 4),
        "precision_ci95": [round(x, 4) for x in wilson_ci(tp, tp + fp)],
        "recall": round(rec, 4),
        "recall_ci95": [round(x, 4) for x in wilson_ci(tp, tp + fn)],
        "f1": round(f1, 4),
    }


def mcnemar_exact(base_pass: list[int], treat_pass: list[int]) -> dict[str, Any]:
    """Exact two-sided McNemar test on paired binary outcomes."""
    assert len(base_pass) == len(treat_pass)
    b = sum(1 for x, y in zip(base_pass, treat_pass) if x == 1 and y == 0)  # baseline only
    c = sum(1 for x, y in zip(base_pass, treat_pass) if x == 0 and y == 1)  # treatment only
    n = b + c
    if n == 0:
        p_val = 1.0
    else:
        k = min(b, c)
        tail = sum(math.comb(n, i) for i in range(0, k + 1)) / (2**n)
        p_val = min(1.0, 2.0 * tail)
    return {
        "n_pairs": len(base_pass),
        "both_pass": sum(1 for x, y in zip(base_pass, treat_pass) if x == 1 and y == 1),
        "both_fail": sum(1 for x, y in zip(base_pass, treat_pass) if x == 0 and y == 0),
        "baseline_only_pass": b,
        "analytics_only_pass": c,
        "p_value": round(p_val, 6),
    }


def paired_bootstrap_ci(
    base_vals: list[float],
    treat_vals: list[float],
    *,
    n_boot: int = 10000,
    seed: int = 42,
) -> dict[str, float]:
    """Paired bootstrap 95% CI for mean(treat - base)."""
    assert len(base_vals) == len(treat_vals)
    n = len(base_vals)
    if n == 0:
        return {"mean_diff": 0.0, "ci95_low": 0.0, "ci95_high": 0.0}
    diffs = [t - b for b, t in zip(base_vals, treat_vals)]
    obs = sum(diffs) / n
    rng = random.Random(seed)
    samples: list[float] = []
    for _ in range(n_boot):
        s = sum(diffs[rng.randrange(n)] for _ in range(n)) / n
        samples.append(s)
    samples.sort()
    lo = samples[int(0.025 * n_boot)]
    hi = samples[int(0.975 * n_boot)]
    return {
        "mean_diff": round(obs, 4),
        "ci95_low": round(lo, 4),
        "ci95_high": round(hi, 4),
    }


# ---------------------------------------------------------------------------
# Pure-Python TF-IDF + K-Means++ clustering & ARI/NMI for blind reconstruction
# ---------------------------------------------------------------------------

_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
        "have", "has", "had", "not", "but", "into", "about", "what", "which", "who",
        "tool", "call", "calling", "using", "opsledger", "check", "find", "get",
        "list", "look", "need", "data", "info", "information", "customer", "customers",
    }
)


def _tokenize(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9_-]{3,}", text.lower())
    return [w for w in words if w not in _STOPWORDS]


def _tfidf_vectors(docs: list[str]) -> list[dict[str, float]]:
    tokenized = [_tokenize(d) for d in docs]
    n_docs = len(docs)
    df: Counter[str] = Counter()
    for toks in tokenized:
        df.update(set(toks))
    vecs: list[dict[str, float]] = []
    for toks in tokenized:
        tf = Counter(toks)
        vec: dict[str, float] = {}
        norm_sq = 0.0
        for tok, cnt in tf.items():
            idf = math.log((1 + n_docs) / (1 + df[tok])) + 1.0
            w = (1.0 + math.log(cnt)) * idf
            vec[tok] = w
            norm_sq += w * w
        norm = math.sqrt(norm_sq) or 1.0
        vecs.append({k: v / norm for k, v in vec.items()})
    return vecs


def _cosine_sim(a: dict[str, float], b: dict[str, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(v * b.get(k, 0.0) for k, v in a.items())


def _spherical_kmeans(vecs: list[dict[str, float]], k: int, seed: int = 42, restarts: int = 12) -> list[int]:
    n = len(vecs)
    if n == 0:
        return []
    k = min(k, n)
    best_labels = [0] * n
    best_inertia = float("inf")
    rng = random.Random(seed)

    for _ in range(restarts):
        # k-means++ style seeding on cosine distance
        centers: list[dict[str, float]] = [dict(vecs[rng.randrange(n)])]
        while len(centers) < k:
            dists = [
                min(max(0.0, 1.0 - _cosine_sim(v, c)) for c in centers) ** 2
                for v in vecs
            ]
            total = sum(dists)
            if total <= 1e-12:
                centers.append(dict(vecs[rng.randrange(n)]))
                continue
            r = rng.random() * total
            acc = 0.0
            chosen = n - 1
            for idx, d in enumerate(dists):
                acc += d
                if acc >= r:
                    chosen = idx
                    break
            centers.append(dict(vecs[chosen]))

        labels = [0] * n
        for _iter in range(30):
            changed = False
            for i, v in enumerate(vecs):
                best_c = max(range(k), key=lambda c: _cosine_sim(v, centers[c]))
                if best_c != labels[i]:
                    labels[i] = best_c
                    changed = True
            # Recompute normalized centroids
            for c in range(k):
                members = [vecs[i] for i in range(n) if labels[i] == c]
                if not members:
                    continue
                acc_vec: dict[str, float] = defaultdict(float)
                for m in members:
                    for tok, w in m.items():
                        acc_vec[tok] += w
                norm = math.sqrt(sum(w * w for w in acc_vec.values())) or 1.0
                centers[c] = {tok: w / norm for tok, w in acc_vec.items()}
            if not changed:
                break

        inertia = sum(max(0.0, 1.0 - _cosine_sim(vecs[i], centers[labels[i]])) for i in range(n))
        if inertia < best_inertia:
            best_inertia = inertia
            best_labels = list(labels)

    return best_labels


def adjusted_rand_index(true_labels: list[str], pred_labels: list[int]) -> float:
    """Compute Hubert-Arabie Adjusted Rand Index."""
    n = len(true_labels)
    if n < 2:
        return 0.0
    contingency: Counter[tuple[str, int]] = Counter(zip(true_labels, pred_labels))
    a_counts = Counter(true_labels)
    b_counts = Counter(pred_labels)

    def comb2(x: int) -> int:
        return x * (x - 1) // 2

    sum_comb_c = sum(comb2(v) for v in contingency.values())
    sum_comb_a = sum(comb2(v) for v in a_counts.values())
    sum_comb_b = sum(comb2(v) for v in b_counts.values())
    total_comb = comb2(n)
    if total_comb == 0:
        return 0.0
    expected = (sum_comb_a * sum_comb_b) / total_comb
    max_idx = 0.5 * (sum_comb_a + sum_comb_b)
    denom = max_idx - expected
    if abs(denom) < 1e-12:
        return 1.0 if sum_comb_c == expected else 0.0
    return (sum_comb_c - expected) / denom


def normalized_mutual_info(true_labels: list[str], pred_labels: list[int]) -> float:
    """Compute arithmetic-mean Normalized Mutual Information (NMI)."""
    n = len(true_labels)
    if n == 0:
        return 0.0
    a_counts = Counter(true_labels)
    b_counts = Counter(pred_labels)
    joint = Counter(zip(true_labels, pred_labels))

    def entropy(counts: Counter[Any]) -> float:
        h = 0.0
        for c in counts.values():
            p = c / n
            if p > 0:
                h -= p * math.log(p)
        return h

    h_a = entropy(a_counts)
    h_b = entropy(b_counts)
    mi = 0.0
    for (a, b), c in joint.items():
        p_ab = c / n
        mi += p_ab * math.log(p_ab / ((a_counts[a] / n) * (b_counts[b] / n)))
    denom = 0.5 * (h_a + h_b)
    return (mi / denom) if denom > 1e-12 else 0.0


def blind_intent_clustering(
    server_contexts: list[str],
    true_intents: list[str],
    *,
    seed: int = 42,
) -> dict[str, Any]:
    """Cluster server-only `context` strings and score against hidden intent labels."""
    if not server_contexts:
        return {"n_docs": 0, "k": 0, "ari": 0.0, "nmi": 0.0, "chance_ari_mean": 0.0}
    k = len(set(true_intents))
    vecs = _tfidf_vectors(server_contexts)
    pred = _spherical_kmeans(vecs, k=k, seed=seed)
    ari = adjusted_rand_index(true_intents, pred)
    nmi = normalized_mutual_info(true_intents, pred)

    # Permutation chance baseline (200 shuffles)
    rng = random.Random(seed)
    chance_aris: list[float] = []
    shuffled = list(pred)
    for _ in range(200):
        rng.shuffle(shuffled)
        chance_aris.append(adjusted_rand_index(true_intents, shuffled))

    return {
        "n_docs": len(server_contexts),
        "k": k,
        "ari": round(ari, 4),
        "nmi": round(nmi, 4),
        "chance_ari_mean": round(sum(chance_aris) / len(chance_aris), 4),
        "pred_clusters": pred,
    }


def blind_broken_tool_ranking(all_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rank domain tools strictly from server-side logs (errors + empties + retries + feedback mentions)."""
    domain_tools = ("search_records", "get_customer", "list_invoices", "get_ticket", "list_deployments")
    calls = Counter()
    errors = Counter()
    empties = Counter()
    retries = Counter()
    fb_mentions = Counter()

    prev_tool_by_run: dict[str, tuple[str, bool]] = {}
    for e in all_events:
        if e.get("event_type") != "tool_call":
            continue
        tool = str(e.get("tool"))
        if tool == "feedback":
            text = f"{(e.get('arguments') or {}).get('description', '')} {(e.get('arguments') or {}).get('context', '')}".lower()
            for dt in domain_tools:
                if dt in text or any(k in text for k in FAULT_KEYWORDS.get(dt, ())[:2]):
                    fb_mentions[dt] += 1
            continue
        if tool not in domain_tools:
            continue
        calls[tool] += 1
        had_err = bool(e.get("error"))
        had_empty = bool(e.get("is_empty"))
        if had_err:
            errors[tool] += 1
        if had_empty:
            empties[tool] += 1
        rid = str(e.get("run_id") or "_no_run")
        prev = prev_tool_by_run.get(rid)
        if prev and prev[0] == tool and prev[1]:
            retries[tool] += 1
        prev_tool_by_run[rid] = (tool, had_err or had_empty)

    rows: list[dict[str, Any]] = []
    for dt in domain_tools:
        c = calls[dt]
        err_rate = errors[dt] / c if c else 0.0
        emp_rate = empties[dt] / c if c else 0.0
        ret_rate = retries[dt] / c if c else 0.0
        # Composite anomaly score from server-only telemetry
        anomaly_score = err_rate + 0.5 * emp_rate + 0.5 * ret_rate + 0.1 * fb_mentions[dt]
        rows.append(
            {
                "tool": dt,
                "calls": c,
                "error_rate": round(err_rate, 4),
                "empty_rate": round(emp_rate, 4),
                "retry_rate": round(ret_rate, 4),
                "feedback_mentions": fb_mentions[dt],
                "anomaly_score": round(anomaly_score, 4),
            }
        )
    rows.sort(key=lambda r: r["anomaly_score"], reverse=True)
    return rows

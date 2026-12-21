---
name: ambitious
description: Turn a prompt or ask into a deeper, longer-horizon version and plan its subagent fan-out. Asks what a top professional would do, which raw material and methods they would use, and what outside evidence would prove the result right, then rewrites the prompt to ask for exactly that. Use for "make this more ambitious", "deeper version", "go bigger", "longer horizon", "level up this prompt" or "what would an expert do here".
allowed-tools: "Read,Write,Edit,Bash,Glob,Grep,WebSearch,WebFetch"
---

# Ambitious

Make the ask deeper, not bigger. Depth means better source material, stronger methods and an outside test of correctness. Scope stays fixed unless the user widens it. Every addition must change what gets done or how it is judged. Cut anything that only adds length.

## 1. Pin down the original ask

Restate the ask in one sentence: the deliverable, the audience and the decision it serves. Read the files, links or context the user pointed to before going further. Ask one question only when the field or deliverable is truly ambiguous. Otherwise state your assumption and continue.

## 2. Answer the four questions

Answer each explicitly and concretely. Name real sources, tools and people rather than categories.

1. **What a top professional would do that the user is not asking for.** Name the field and the seniority, such as a staff security engineer or a seasoned investigative reporter. List the 2–4 moves that separate their work from a competent first pass: the question they would reframe, the baseline they would establish and the failure they would rule out.
2. **The rawest material they would start from.** Replace digested inputs (summaries, blog posts, dashboards, the user's paraphrase) with primary ones: source code, logs, raw data, original papers, filings, transcripts, specifications, user sessions. Say where each one lives and how to get it.
3. **Their specific methods and tools.** Name techniques and instruments, such as differential testing, `git bisect`, ablations, a power analysis, a reproduction script, interviews with a named role, or a profiler. Each method should attach to a step of the work.
4. **What, other than you or the user, would show the result is right.** Name an external check: a test suite or benchmark, a reproduction from scratch, a measurement against ground truth, a domain expert, a prediction that can come true or fail, or a reviewer with no stake in the result. Define what passing looks like before the work starts.

## 3. Extend the horizon and pick facets

- **Horizon:** describe the outcome at a longer time frame, such as next quarter or the next three iterations. Note what this work should leave behind for those steps, such as a reusable script, a dataset, a decision record or a test. Pull only the parts of the future that change today's work into the rewrite.
- **Facets:** consider technical, user or stakeholder, risk and failure modes, cost and effort, and evidence. Add domain facets where they apply, such as legal or ethics. Keep a facet only if it changes a task, a method or the acceptance check. Name the facets you dropped in one line so the user can restore one.

## 4. Rewrite the prompt

Write the deepened prompt as a self-contained ask the user could paste into a fresh session. It should cover:

- the goal and the decision it serves
- the raw sources to start from (answer 2)
- the methods to apply, step by step (answer 3)
- the expert moves to include (answer 1) and the longer-horizon deliverables
- the acceptance check, with the pass criterion (answer 4)
- out of scope: what stays excluded, so depth does not become breadth

## 5. Plan the subagent fan-out

Split the rewritten task into pieces that can run in parallel without waiting on each other. Use as many subagents as there are truly independent pieces, and no more. Two pieces that share a file, a decision or an output belong together. Do small or tightly coupled work in the main thread.

For each piece, give:

- **Name and goal:** one line.
- **Self-contained brief:** the context it needs, inputs with paths or URLs, the method, what is already ruled out, the expected output format and when to stop. A subagent knows only its brief.
- **Dependencies:** none for parallel pieces. List sequential pieces separately.

Add one **independent verification** piece tied to answer 4. Brief it with the acceptance criterion and the artifacts, never with the expected conclusion. Run it after the work pieces finish, from a fresh agent or the external check itself. Finish with a synthesis step in the main thread that reconciles results and reports what passed and what remains open.

## 6. Present, then proceed

By default, show the four answers, the rewritten prompt and the fan-out plan as a table of agent, goal, inputs and output, plus the verification step. Then stop and ask whether to proceed. Run the fan-out only after the user says go. If the user asked to execute directly, run it immediately. If they asked only for the rewrite, stop after step 4. When executing, launch independent agents in one batch, wait for their results without predicting them, and report the verification outcome faithfully, including failures.

## Worked example

**Ask:** "Write a blog post on why our RAG chatbot hallucinates."

1. **Professional:** an ML evaluation lead would first measure how often it hallucinates and where, separate retrieval misses from generation errors, and compare against a no-retrieval baseline before explaining any cause.
2. **Raw material:** 200 sampled production transcripts with retrieved chunks and logged scores, not the support team's summary of complaints.
3. **Methods:** label a stratified sample with a claim-level faithfulness rubric. Compute retrieval recall at k against gold passages. Run an ablation with oracle retrieval to isolate the generator.
4. **Outside proof:** a second annotator's labels reaching agreement of at least 0.7 (Cohen's κ), and the oracle-retrieval rerun reproducing the claimed split between retrieval and generation errors.

**Horizon and facets:** keep the labeled set as a regression eval for future releases. Keep evidence and risk. Drop the cost facet, since it does not change this analysis.

**Rewrite (abridged):** "Using 200 sampled production transcripts, label claim-level faithfulness, attribute each error to retrieval or generation using recall at k and an oracle-retrieval ablation, and write the post from those numbers. Save the labeled set and scripts as a regression eval. Passing means a second annotator reaches κ of at least 0.7 and the ablation reproduces the attribution. Out of scope: proposing fixes."

**Fan-out:** first, sequentially, (A) sample and export the 200 transcripts and build the labeling sheet; B, C and the labeling all need its output. Then, in parallel: (B) compute retrieval recall at k on A's sample, and (C) run the oracle-retrieval ablation on A's sample, while the main thread does the claim-level labeling. After those finish, (V) an independent annotator agent labels a 50-item subset blind. Synthesis and the draft stay in the main thread because they depend on every other piece.

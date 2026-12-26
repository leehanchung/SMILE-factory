# Who is Hanchung Lee?

Does shortening a name change which person a model identifies? In a December 26, 2026 CLI pilot, 11 of 36 replies to “Who is Hanchung Lee?” identified the intended writer. Only 1 of 36 replies to “Who is Han Lee?” did so. The longer name yielded a specific match in four model configurations. The short name yielded one in Claude Sonnet 5.6.

![Each row compares three trials per name. The longer name had 11 strict matches and the short name had one.](pilot.png)

## What counted

The target was the machine learning writer behind leehanchung.github.io. The two questions supplied no employer, field or publication. A single reviewer assigned grades after seeing the answers. The [trial table](pilot.csv) contains the exact prompts, model labels and grades. It omits response text, so readers can recompute the counts but cannot independently audit each judgment.

- **Match** identifies the writer through a distinctive detail such as the blog address, handle or specific Claude Agent Skills article. A qualified answer can count even if it lists other people.
- **Partial** suggests an AI writer without a distinctive detail.
- **Other** suggests a different person or fictional character without a plausible target match.
- **Unsure** gives no identifiable candidate.

Each name received 36 answers from the same 12 configurations. Counting partial answers too changes the totals to 12 and 4. Some answers pointed to a compiler engineer with a similar name. Asking for clarification is reasonable for ambiguous names. This measures spontaneous identification of one target, not general factual accuracy.

## CLI pilot

Three fresh sessions per name and model. Trials alternated the two prompts, starting with the longer name. The Claude runs disabled tools. The retained Codex runs used fresh configuration directories, read-only execution and disabled shell, memory and web search. Gemini used agy with high effort. No web calls were observed, although Gemini still had tools available. Earlier Codex and Sonnet 5.5 batches were excluded and repeated after context or prompt issues.

Account context, serving defaults and correlated samples limit interpretation. The model labels describe CLI selections. No claim about inclusion in pretraining follows from these results.

## Direct API replication protocol

**Protocol only.** The direct API replication was intentionally left unrun. No direct API responses are included in the graphic. Treat this as a separate experiment. It removes the CLI instruction prefix and uses only the two literal questions. Use one independent request per trial and no tools, search grounding, conversation history or profile. Run ten trials per name per model. Each model receives the same seeded order and a requested 1,024-token output ceiling. Provider sampling defaults and reasoning token accounting can differ. Verify accessible model IDs with each provider before running. Never silently substitute a model for a CLI label.

From this directory using Python 3.11 or later, preview the plan without credentials or spending money.

```sh
python3 -m unittest -q
python3 run.py --provider openai --model gpt-6.3-astra
python3 plot.py pilot.csv pilot.svg
uv run --no-project --with resvg-py python -c 'import resvg_py; open("pilot.png","wb").write(resvg_py.svg_to_bytes(svg_path="pilot.svg",width=1620))'
```

For an approved paid run, supply OPENAI_API_KEY, ANTHROPIC_API_KEY or GEMINI_API_KEY through the environment. Use the corresponding provider flag openai, anthropic or google and append `--execute`. Requests go directly to the provider over HTTPS. This still requires internet connectivity for inference.

Keep the ignored runs directory private. It contains request bodies, redacted request headers and successful JSON responses. A failed call stops the run. Check usage before resuming with the same command because an interrupted call might have been billed. Run one process per model and log directory. Use a new log directory if changing settings.

Before grading, inspect returned model identifiers and flag incomplete, blocked or tool-assisted responses separately. Blind the model label, apply the rubric above and report exclusions and denominators. Keep per-model comparisons separate from the earlier three-trial pilot.

# Attribution

This skill is adapted from [Jasper1277/muse-video-replica](https://github.com/Jasper1277/muse-video-replica),
which is MIT licensed. The upstream license, including its copyright notice
(`Copyright (c) 2026 Jasper1277`), is preserved unchanged in [`LICENSE`](LICENSE) in this directory.

- Upstream commit (pinned): `56f8cb21bc690919af6774cf47a36c48c80cf92c` (branch `main`)
- Upstream paths adapted: `SKILL.md`, `README.md`, `references/01-workflow.md`,
  `references/02-prompt-templates.md`, `references/03-agent-instructions.md`,
  `references/04-pitfalls.md`

The upstream method and measured data are in turn condensed from Eric (@LiEvancool)'s public article
"Replicating viral videos 1:1 with Muse: 10 teardown cases, the 4-step method and 5 hard pitfalls"
(<https://x.com/LiEvancool/status/2129942885785325971>). Case data, template fields and engineering
boundaries belong to the original author.

## Separate source: camera post (not part of the MIT upstream)

[`references/camera-controls.md`](references/camera-controls.md) draws ideas and settings data from a different public post, which is **not** part of Jasper1277's repository and is **not** covered by its MIT license:

- Call_sLy31, post on why AI video looks fake even in HD (<https://x.com/Call_sLy31/status/2134597610761805880>).
- Used: the ideas (describe a real shoot rather than a flawless picture, lens and focal-length effects, deliberate imperfection, physical plausibility, a single palette card, one job per reference) and the settings values (50mm, T2.8, Pro-Mist 1/8, 24fps, 180° shutter).
- Not reproduced: the post's wording. The section is a short English summary written for this skill, not a translation of the post, and its example prompt is original wording. No text, image or video from the post is copied. The post's rights stay with its author.
- Everything marked [Added] in that file (card, definitions, angle control, static-viewpoint vs. orbit rules, worked example) is original to this skill.

## Local modifications

1. Fully translated from Chinese to English (`SKILL.md` and all references).
2. Reference files renamed to hstack's `kebab-case.md` convention without number prefixes:
   `workflow.md`, `prompt-templates.md`, `agent-instructions.md`, `pitfalls.md`.
3. `allowed-tools` added to the `SKILL.md` frontmatter (required by the Codex manifest).
4. Platform assumptions replaced with portable options: Mac-only install, Douyin/Jianying references and
   X/YouTube-only acquisition became generic package-manager, video-editor and source-acquisition guidance.
   Muse-specific limits are kept, labeled as the reference target and as facts to re-verify.
5. Added a per-shot camera card (framing; angle with azimuth, elevation, tilt, roll; position with camera
   height and horizontal distance; movement, lens, focus, exposure, look, continuity), camera sections in
   the prompt templates, a concise object/product variant, and eight continuity checks. Field definitions
   and the static-viewpoint vs. timed-orbit rules live in `references/camera-controls.md`, which is
   authored separately from the upstream material (see the separate source above).
6. Added explicit approval gates: no upload of media and no paid or quota-consuming generation (including
   generating a new first frame) without user approval, unless the user has already authorised that
   specific action.
7. Prompt length guides restated in English words (the upstream character ranges came from Chinese prose), templates made compressible, provenance tags (measured, estimated, requested) added to the camera card, and the ffmpeg contact-sheet command changed to numbered sheets that cover the whole clip.
8. Added a per-source media workspace convention and dropped the upstream README's install section
   (hstack installs through its plugin manifests).

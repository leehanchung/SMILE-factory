---
name: muse-video-replica
description: Break a reference short video into a prompt pack for Meta Muse Video (or another image-to-video or text-to-video generator) to replicate it, with measured specs, a per-shot camera card and continuity checks, then rework a drifting result by fixing only the dimension that drifted. Use when the user gives a reference video and says "replicate this with Muse", "make a same-style version", "turn this into video-generation prompts", "reverse-engineer this clip", or "the replica doesn't match".
allowed-tools: "Read,Write,Edit,Bash,Glob,Grep"
---

# Muse Video Replica

Measure first, then write. Translate every abstract compliment into an instruction a camera and a physics engine can execute.

Adapted from an open-source skill; see `ATTRIBUTION.md` for source, license and pinned commit.

## When to use / not use

Use when:

- The clip is a short video with one or a few people, about 10 seconds: close-up selfie, full-body dance, outfit-change beat edit, product showcase.
- You have the source file and can run ffmpeg locally.
- The goal is "recognizably the same clip", not "any clip on a similar topic".

Do not use (say so and switch approach):

- Long Mandarin (or other) spoken-word monologue or scripted dialogue.
- Complex multi-person group dance in one take longer than 20 seconds.
- Large mirror reflections combined with complex close-up hand magic.
- Commercial delivery that requires native 4K 60fps.

Boundary with `rea-video` (if installed): `rea-video` answers "how was this video made"; this skill "makes it again". If both could trigger, characterize with `rea-video` first, then come back here.

## Fact check before starting (these go stale)

Reference target: Meta Muse Video. Limits below were measured when the source skill was written; verify before relying on them, and if you cannot verify, write to the conservative value and say so in the delivery.

- Native output tops out at 720p / 24fps.
- One generation is capped at 10 seconds.
- A reference-image filename containing non-ASCII characters triggered an upstream HTTP 400.
- Audio is generated natively, but uploading the original track is not accepted.

If the user targets a different generator, replace these four with that generator's limits (max clip length, native resolution/fps, upload constraints, audio handling) and keep the rest of the workflow unchanged. Do not assume a particular platform, editor or OS.

## Safety and approvals

- Do not upload anything (source video, frames, faces, audio) to any service, and do not run any paid or quota-consuming generation (including a new first frame), unless the user has approved that specific action. If they have already authorised it in this conversation or in standing instructions, proceed within that scope without asking again; otherwise ask first. Preparing prompts and running local ffmpeg analysis needs no approval.
- When asking, state what leaves the machine, where it goes, and the expected cost or quota.
- Work on local copies; never overwrite the original source.

## Workspace

Put the source, extracted frames, audio, contact sheets, grids, segments and deliverables in one folder per source. In Han's environment that folder is `/Users/han/projects/media/<source>`; elsewhere use a per-source directory in the current project. Use ASCII-only names (for example `v01_first_frame.png`).

## Four-step workflow

Full operating detail is in [references/workflow.md](references/workflow.md).

1. **Measure hard numbers with tools**: `ffprobe` for frame size, frame rate and exact duration; `ffmpeg` for a clean first frame, numbered 2fps 4x3 contact sheets that cover the whole clip (6 s per sheet, with a cell-to-time mapping) and a 16 kHz mono audio track. Obtain the source by a method that fits the platform and its terms: a file the user already has, a download tool such as `yt-dlp` for public pages when permitted, or a manually saved MP4 when a site blocks command-line access.
2. **Read coordinates and real flaws**: overlay a 10% grid on key frames and read head-top, eye-line and shoulder-line percentages; separate camera motion from subject motion; note shadow grain, motion smear, blink spacing and shadow side; screen the first frame for stickers, watermarks, blinks and black frames. Record each shot on a **camera card** (framing; angle = azimuth, elevation, tilt, roll; position = camera height and horizontal distance; movement, lens, focus, exposure, look, continuity), defined in [references/camera-controls.md](references/camera-controls.md). A static clip from a new viewpoint needs a new matching first frame; a timed orbit starts from the original first frame.
3. **Route by shot type and fill a template**: close-up or single-take micro-expression goes to the micro-physiology tier; full-body dance, fast multi-shot cuts and segmented clips go to the strong-verb tier; an object or product as the hero goes to the concise object variant (template D). Length guides per tier, in English words, are in the routing table in the workflow; templates are ceilings you may compress. Over 10 seconds, split into segments. Templates: [references/prompt-templates.md](references/prompt-templates.md).
4. **Avoid the 5 hard pitfalls** (non-ASCII filenames, the 10 s cap, original audio cannot be uploaded, the 720p/24fps ceiling, small handheld props and corner mirrors in violent motion), then run the **continuity checks** in the workflow. Details: [references/pitfalls.md](references/pitfalls.md).

## Deliverables

1. **Source breakdown**: measured specs, replication handles (3-5), a camera card per shot, what was stripped (watermark, sticker, hard subtitles, letterbox), and generator-specific reminders.
2. **Plan A, image-to-video**: first sentence locks frame 0; include an ASCII-only first-frame path; image first, text second.
3. **Plan B, text-to-video or face-swap**: pure text, rebuilding subject and scene from an 80-120 word photographic description. No frame-0 or reference-image upload sentence; the opening composition is described in text.
4. **Clean first-frame image prompt** when the first frame has a watermark or sticker, or an original face is needed.
5. **Final checklist** (see workflow): no empty adjectives, timeline continuous from 0.00 to segment end, sound layer and negative list complete, left/right stated from the viewer's side, continuity checks passed.

## Hard rules

- Write the timeline in measured seconds. Never "about" or "a bit faster".
- Tag every number on the camera card by provenance. **Measured**: pixels, percentages, times, cut points, BPM, read from ffprobe, ffmpeg, a grid or the audio, with the source named. **Estimated**: lens mm, metres, degrees (azimuth, elevation, tilt, roll), inferred from perspective cues; write them as estimates and never as readings. **Requested**: targets the user asked for that the source does not show (a new viewpoint, a new lens). If a value is none of these, delete the line instead of inventing it. Tags live on the card; the prompt itself states the values plainly.
- Gear names, "50mm", "24fps" and "180° shutter" in a prompt are style cues, not guarantees. The platform's native frame rate and resolution are facts to verify, not prompt outcomes.
- Reuse the subject-and-outfit lock paragraph verbatim across segments.
- Write the full negative list every time; do not trust the model's judgment.
- Every shot gets a camera card, and the prompt's camera section is generated from the card, not improvised.
- Rework, do not rewrite: when a result drifts, change only the 1-2 paragraphs that caused the drift.

## Compliance

For learning, self-testing and your own footage. Replicating someone else's video, removing platform watermarks, or using another person's likeness commercially can infringe rights. "1:1 replica" is not a way around copyright; confirm authorization before publishing. Confirm likeness rights for face-swap versions, and trademark/copyright for logos or film clips. Disclose the source of derivative work when publishing.

## References

| File | Contents |
|---|---|
| [references/workflow.md](references/workflow.md) | Four steps in full, camera card, continuity checks, segmentation rules, abstract-term translation table, delivery template |
| [references/camera-controls.md](references/camera-controls.md) | Camera card field definitions and portable camera vocabulary (azimuth, elevation, tilt, roll, height, distance, movement, lens, focus, exposure, look, continuity), static-viewpoint vs. orbit rules, worked example |
| [references/prompt-templates.md](references/prompt-templates.md) | Micro-physiology and strong-verb fill-in templates, clean first-frame prompt, object/product variant |
| [references/agent-instructions.md](references/agent-instructions.md) | Two agent instructions (single-clip breakdown, targeted rework) plus ffmpeg commands |
| [references/pitfalls.md](references/pitfalls.md) | The 5 hard pitfalls, 4 categories to avoid, fact-check list, common misjudgments, compliance |
| [ATTRIBUTION.md](ATTRIBUTION.md) | Upstream source, pinned commit, license, local modifications |
| [LICENSE](LICENSE) | Upstream MIT license, preserved |

## Source

Method and measured data are condensed from Eric (@LiEvancool)'s public article "Replicating viral videos 1:1 with Muse: 10 teardown cases, the 4-step method and 5 hard pitfalls" (https://x.com/LiEvancool/status/2129942885785325971), via the open-source skill https://github.com/Jasper1277/muse-video-replica (MIT, pinned in `ATTRIBUTION.md`). This is an executable reorganization, not a reprint of the article. The camera reference additionally draws ideas from a separate post by @Call_sLy31 (https://x.com/Call_sLy31/status/2134597610761805880), summarised in original English; that post is not part of the MIT upstream (see `ATTRIBUTION.md`).

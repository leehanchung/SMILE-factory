# Hard Pitfalls, Boundaries and Re-check List

## Muse's 5 engineering pitfalls

These were measured on Meta Muse Video. For another generator, check whether the same limit exists and substitute its value.

### 1. Reference-image filename contains non-ASCII characters

Uploading a first frame with such a name triggered an upstream HTTP 400 before the job even entered the queue.

Workaround: always name first frames with ASCII letters, digits and underscores (for example `v01_first_frame.png`), and keep the upload order "image first, text second".

### 2. A single clip is capped at 10 seconds

Cramming an 11 or 15 second source into one prompt makes the model fast-forward, swallow dance steps in the middle, or break the motion.

Workaround: split anything over 10 seconds into segments of at most 10 seconds, preferably at the source cut points. For a long single take, split evenly and start segment 2 from the previous segment's generated last frame. Reuse the subject paragraph verbatim.

### 3. Audio is native, but the original track cannot be uploaded

Omit the sound layer and the model adds random mismatched music or odd noises; writing a hit song's title does not make it sing the original.

Workaround: always write the sound layer explicitly, even for quiet clips (room tone, breath, no music). When the source is a copyrighted hit song in any language, stabilize the action with a pure beat at the same BPM, then lay the original audio in your own video editor after generation, only if you have the right to use it.

### 4. Native quality ceiling is 720p / 24fps

If the source is 4K 60fps, pushing the model to output 4K 60fps wastes prompt weight on useless quality words.

Workaround: write motion pacing to real seconds, judge expectations at native 720p/24fps; if you need higher sharpness, run super-resolution after generation.

### 5. Violent motion with small bags, and corner mirrors

In a hot-dance turn, small handheld bags teleport and deform; a large corner mirror wall spawns a second, unsynchronized double.

Workaround: for high-energy dance replicas, delete handheld small bags and avoid large mirror walls; for a twirling short skirt, state explicitly the same-color safety shorts underneath.

## 4 categories not worth forcing

For these four, change approach instead of grinding on Muse:

1. **Long spoken Mandarin monologue or scripted dialogue**: Mandarin articulation is weak, so long lines come out with odd accents or drifting lip shapes. Switch to closed-mouth micro-expression or lightly moving lips with no sound, and add Mandarin audio and a lip-sync tool afterward.
2. **Complex multi-person group dance over 20 seconds in one take**: chaining 3+ segments accumulates drift in faces, clothing detail and background perspective. Split into 6-10 second highlight cuts, or hide the seams with the source's cut rhythm.
3. **Large mirror reflection + complex close-up hand magic**: mirror reflection and physical action fall out of sync; fast object swaps with crossed fingers remain a high-frequency clipping zone. Avoid mirror backgrounds when replicating the idea, and simplify finger interactions into large-silhouette limb actions.
4. **Commercial delivery needing native 4K 60fps**: native ceiling is 720p/24fps, and post interpolation and upscaling cannot supply real optical micro-detail. Use it only to test viral ideas, validate concepts, or make animatics; pick live shooting or a higher-resolution model for high-spec commercial work.

## Re-check list before each job

These facts change with product upgrades; spend two minutes confirming before starting:

- [ ] Is the per-clip limit still 10 seconds?
- [ ] Is native output still 720p / 24fps?
- [ ] Do non-ASCII filenames still trigger a 400?
- [ ] Is first-frame upload for image-to-video still supported, and where is the entry?
- [ ] Does the audio layer still accept text description and refuse an uploaded original track?
- [ ] What are the count and size limits for reference images per upload?

If you cannot confirm, write to the conservative value and say in delivery: "this was written to the old boundaries and may have been relaxed".

## Common misjudgments

- **Longer prompt is more faithful**: wrong. Detail helps close-ups; on full-body dance it steals weight from the action. Control length by tier (English word guides are in the workflow routing table); compress templates rather than padding them.
- **A similar first frame is enough**: wrong. Camera pushing in by itself at second 3 or a deforming face usually means coordinates and camera were not pinned; fill the camera card.
- **The model understands "premium feel"**: wrong. Empty words make it fill in at random and every draw differs.
- **The source sound can just be pasted**: wrong. The original track cannot be uploaded; write the sound layer explicitly and add the track in post if licensed.
- **Segmenting anywhere is fine**: wrong. Prefer source cut points; for even splits, check each segment's first frame by eye and run the continuity checks.

## Compliance and copyright

- Replicating someone else's video for learning, breakdown and self-testing is different from publishing, commercial use or client work. The latter needs authorization of the material.
- Removing platform watermarks, or moving another person's portrait into commercial content, is high risk; do not use this method to get around that.
- With a real person's face in a face-swap version, confirm likeness rights; with brand logos or film clips, confirm trademark and copyright.
- When publishing externally, labeling the source of derivative work is cheaper than explaining afterward.
- No upload, paid generation or posting happens without the user's explicit approval for that action, unless they have already authorised that specific action.

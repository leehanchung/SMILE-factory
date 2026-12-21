# Two Agent Instructions

Run in Claude Code, Codex or Cursor; swap in your video path. The point is to make the agent actually call ffprobe/ffmpeg to measure, not write from imagination.

## 1. Single-video 1:1 replication breakdown

```text
Break the reference video below into a prompt pack I can feed to Meta Muse Video (or another video generator) for a 1:1 replica.
Video path or public link: <local MP4 path, or X/YouTube link>
Workspace folder: <per-source folder, e.g. /Users/han/projects/media/<source>>

Do the steps in order; do not skip ahead from imagination:

1. Evidence: run local ffprobe / ffmpeg to probe frame size, exact duration, frame rate, audio streams and shot cut points. Export an ASCII-named first-frame PNG (if second 0 is black, move later until a clear frame), numbered 2 fps 4x3 contact-sheet JPGs that cover the whole clip (6 s per sheet) plus a note mapping sheet, row and column to seconds, key-frame grids with a 10% percentage grid overlay, and a 16 kHz mono WAV.
2. Check every image and listen: read the contact sheet, the 10% grid images and the first-frame PNG one by one. Confirm whether there is a platform watermark, sticker, hard subtitle, letterbox or a blink/blur on the first frame. Verify whether the real audio is breath and room tone only, pure instrumental beat, or a vocal hit song.
3. Camera cards: for every shot (or segment of a single take) fill a camera card with the fields framing, angle (azimuth, elevation, tilt, roll), position (camera height, horizontal distance), movement, lens, focus, exposure, look, continuity. Tag each number measured [M] (pixels, percentages, seconds, BPM, with the command or image it came from), estimated [E] (lens mm, metres, degrees, with the cue used) or requested [R] (a target I asked for); delete a field you cannot support. If I ask for a new static viewpoint, write a new card and a matching first frame (do not reuse the source frame 0); if I ask for a timed orbit, start from the source frame 0 and give start/end azimuth and a time window.
4. Tier and segmentation:
   - total duration <= 10.0 s: single segment;
   - total duration > 10.0 s: prefer splitting at cut points into prompts of <= 10.0 s each; split a single take evenly and verify by eye that each segment's first frame has open, clear eyes; reuse the "subject and outfit lock" paragraph verbatim;
   - close-up / single take uses the micro-physiology tier; full-body dance / fast multi-shot / segmented clips use the strong-verb tier; an object hero uses the object variant. Use the English word-count guides in the workflow routing table; they are guides, and compressing a template is fine.
5. Deliver:
   - source breakdown (measured specs, key replication handles, camera cards, stripped watermark/sticker, generator reminders);
   - Plan A (image-to-video, first sentence locks frame 0, ASCII-only first-frame path, image first and text second);
   - Plan B (text-only / face-swap text-to-video prompt; no frame-0 or uploaded-image sentence, opening composition described in text);
   - if the first frame has a watermark or an original face is needed, an English clean-first-frame image prompt.
6. Final gate: no empty words such as "premium feel / stunning / cinematic quality / full of atmosphere"; every timeline covers 0.00 s to the segment end continuously; sound layer and negative list written; left/right stated from the viewer's side; continuity checks (subject lock identical, anchors present, seam match, card-to-card continuity, orientation, camera vs subject motion, timing sum, audio continuity) all pass.

Constraints: do not upload any file and do not run any paid or quota-consuming generation (including generating a new first frame) unless I have already authorised that specific action in this conversation. Otherwise stop and ask me first; say what would leave the machine and the cost.
```

## 2. Targeted rework when the result does not match

Once the first run is done and the overall frame is right, do not start over. Give the agent the source contact sheet and the failed output and fix only the dimension that drifted.

```text
I ran the earlier prompt in Meta Muse Video (or another generator) and the output still deviates from the source:
- Source video path: <source.mp4>
- Generated video path: <muse_out.mp4>
- What I see: <for example: at 4 s the camera pushes in by itself / an extra finger on the right hand / the face changes during the turn / skin looks like plastic smoothing>
- Previous prompt: <paste the prompt used>
- Previous camera cards: <paste, if available>

Do a targeted fix, not a rewrite:
1. Extract comparison frames of the source and the generated clip at the same timestamps, and locate which dimension drifted: composition coordinates / camera movement / constant anchors / action amplitude / light and skin / sound beat. Map it to the camera-card field (framing, angle, position, movement, lens, focus, exposure, look, continuity) that should have prevented it.
2. Change only the 1-2 paragraphs that caused the deviation and leave everything already matched untouched.
3. If the problem comes from a physical weakness the source triggers in the generator (large mirror duplicates, fast small bags clipping through the body, drifting Mandarin lip sync), say which element to delete or which post-production route to use; do not force it with more adjectives.
4. Output a change log (which sentence changed and why), the updated camera card, and the full updated prompt, ready to copy.
5. Do not upload or generate anything unless I have already authorised that specific action; otherwise stop for my approval first.
```

## Companion commands

```bash
# Probe specs
ffprobe -v error -select_streams v:0 \
  -show_entries stream=width,height,r_frame_rate \
  -show_entries format=duration -of default=nw=1 source.mp4

# First frame + numbered contact sheets for the whole clip (contact_01.jpg, contact_02.jpg, ...)
# Each sheet = 12 cells at 2 fps = 6 s. Cell time = ((sheet - 1) * 12 + row * 4 + col) / 2 s (sheet from 1, row and col from 0)
ffmpeg -y -v error -ss 0.0 -i source.mp4 -frames:v 1 first_frame_clean.png
ffmpeg -y -v error -i source.mp4 -vf "fps=2,scale=360:-1,tile=4x3" -fps_mode passthrough contact_%02d.jpg

# Audio track
ffmpeg -y -v error -i source.mp4 -vn -ac 1 -ar 16000 audio_16k.wav

# 10% grid key frames (optional)
ffmpeg -y -v error -i source.mp4 -vf "fps=1,drawgrid=w=iw/10:h=ih/10:t=1:c=white@0.45" grid_%02d.png

# Concatenate segments
# list.txt has two lines: file 'seg1.mp4' / file 'seg2.mp4'
ffmpeg -f concat -safe 0 -i list.txt -c:v libx264 -crf 18 -c:a aac merged.mp4
```

## Notes when running with an agent

- Explicitly demand "run the local ffprobe/ffmpeg"; otherwise the model tends to make up numbers.
- Require it to paste the raw measurement output back; every coordinate and BPM needs a source.
- For segmentation, require the "subject and outfit lock" to be reused verbatim; do not let it rewrite per segment.
- For rework, change only 1-2 paragraphs and ask for a change log so you can tell whether it over-corrected.
- Never let the agent upload frames or run paid generation without your explicit go-ahead for that action (or an existing authorisation that covers it).

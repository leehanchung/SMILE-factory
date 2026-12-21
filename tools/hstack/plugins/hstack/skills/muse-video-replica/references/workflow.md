# Four-Step Workflow in Full

## Step 0: Decide whether the clip is worth replicating

Before touching ffmpeg, check three things:

1. Does the source have burned-in subtitles, platform watermarks or stickers? If so, produce a clean first frame first; otherwise the model paints the watermark into the whole clip.
2. Is there long spoken-word audio (any language)? If so, switch to closed-mouth micro-expressions or lightly moving lips with no dialogue, and add voice in post.
3. Duration and head count. A complex multi-person group dance over 20 seconds accumulates drift across segments; split it into 6-10 second highlight cuts.

## Step 1: Measure hard numbers with tools

Whatever the source, collect four things before writing:

- Real frame size and exact duration in seconds
- Whether it is a single take, and where the cuts are
- Numbered contact sheets that cover the whole clip, with a cell-to-time mapping (below)
- A separated audio track and its rhythm peaks

Source acquisition (pick what fits; no platform is assumed):

- A file the user already has: use it directly (copy it to the workspace, do not modify the original).
- A public page (for example X or YouTube): a downloader such as `yt-dlp` can fetch the best-quality MP4 where the site's terms allow it.
- A site that blocks command-line access (cookie or anti-bot checks): have the user save the MP4 manually, then analyze locally.

Install ffmpeg with your package manager (`brew install ffmpeg` on macOS, `apt install ffmpeg` on Debian/Ubuntu, `winget install ffmpeg` on Windows).

Three core commands (run in the per-source workspace, for example `/Users/han/projects/media/<source>`):

```bash
# 1. Real resolution, frame rate and exact duration
ffprobe -v error -select_streams v:0 \
  -show_entries stream=width,height,r_frame_rate \
  -show_entries format=duration -of default=nw=1 source.mp4

# 2. ASCII-named first frame (avoids upload HTTP 400 on generators that reject non-ASCII names)
#    and 2 fps 4x3 contact sheets covering the whole clip: contact_01.jpg, contact_02.jpg, ...
#    (no -frames:v limit; -fps_mode passthrough keeps one image per sheet; the last sheet may be partly empty)
ffmpeg -y -v error -ss 0.0 -i source.mp4 -frames:v 1 first_frame_clean.png
ffmpeg -y -v error -i source.mp4 -vf "fps=2,scale=360:-1,tile=4x3" -fps_mode passthrough contact_%02d.jpg

# 3. 16 kHz mono WAV, to check the real sound and beat hits
ffmpeg -y -v error -i source.mp4 -vn -ac 1 -ar 16000 audio_16k.wav
```

Two optional commands for cut points and coordinates:

```bash
# Cut points: timestamps of scene changes
ffmpeg -i source.mp4 -vf "select='gt(scene,0.35)',showinfo" -f null - 2>&1 | grep -o "pts_time:[0-9.]*"

# 10% grid: one frame per second with white grid lines, to read coordinates
ffmpeg -y -v error -i source.mp4 -vf "fps=1,drawgrid=w=iw/10:h=ih/10:t=1:c=white@0.45" grid_%02d.png
```

What the readings mean:

- 1080x1920, 30fps, exactly 6.0 s: the source exceeds Muse's native 720p/24fps. Write motion pacing to real seconds; judge sharpness expectations at 720p.
- Each contact sheet covers 6 seconds (2 fps x 12 cells), so a clip of D seconds gives ceil(D / 6) sheets (10 s gives 2). Never read only `contact_01.jpg`. Cell mapping, with sheet number n (from 1), row r and column c (both from 0, 4 columns): time = ((n - 1) x 12 + r x 4 + c) / 2 seconds. Example: sheet 2, row 0, column 1 is 6.5 s. Write the mapping into your notes, and for exact times use the `showinfo` cut-point command above or extract single frames with `-ss`. Cells after the clip's end in the last sheet are blank. Re-sample with a different `fps=` value if a pose arc needs finer steps; the mapping then uses that rate. `drawtext` timestamps are optional and depend on how your ffmpeg was built.
- Audio energy peaks that line up with on-screen events are real beat hits. Example: a 120 BPM electronic track has a beat every 0.50 s, and strong beats at 2.00 s and 4.00 s line up with two outfit changes.

## Step 2: Read coordinates and real flaws

With all the contact sheets and the audio in hand, do these four things before writing any action.

### 1. Lock framing and displacement with the 10% grid

"Medium close-up" alone is not enough: the model does not know how much of the frame the subject fills, or whether the camera or the person is moving. Overlay a 10% grid on key frames and read percentages:

- Head-top as a percentage of frame height
- The band of frame height the eye line occupies
- Left eye and right eye as percentages of frame width
- Shoulder line as a percentage of frame height

Example: at 0.00 s the subject leans forward, head-top touching 2% of frame height and eye line at 26%-31%; after 3.50 s she leans back, head-top retreats to 20% and the wooden shed and string lights fill the background. The tripod never moved; all framing change came from the person leaning in and out (perspective), not from the camera.

When writing the prompt, pin three things together: the two sets of coordinates, "fixed camera throughout, no digital zoom", and one constant anchor that never changes (for example a thin black strap always visible outside the sweater on the left shoulder). Start orientation text with "all left and right are from the viewer's side" to prevent flipped hands.

### 2. Reverse-engineer imaging flaws to remove the plastic look

People judge real versus AI by the rough edges of a real lens. Look for four things:

- High-ISO grain in the shadows
- Slight motion smear during fast hand waves
- Uneven blink intervals
- Which side the shadows from nose wing and jaw fall on

When the subject turns the head or looks at the camera, write the order a living person follows: eyeballs move first, eyelids lag half a beat, the head follows, the shoulders and neck lift slightly, long hair and garment hems slide to rest last. Writing this order removes most of the puppet feel.

### 3. Check the first frame for three traps

Image-to-video fails most often not in the prompt but in the casually grabbed frame 0. Three traps:

- **Source interference**: stickers all over the image, a platform watermark hidden in the end frame. If you upload the raw frame, the model paints stickers into the whole clip. Fix: write a clean, watermark-free image prompt, regenerate a white-wall first frame with an image generator available to you (Muse Image, Nano Banana Pro or similar), then enter image-to-video. Generation counts as a paid or quota-consuming step and needs user approval unless the user has already authorised that specific action; see SKILL.md.
- **Wrong viewpoint**: if the deliverable is a *static* clip from a new angle (not the source's angle), the source frame 0 is the wrong first frame. Make a new first frame that matches the new camera card (same approval rule). A *timed orbit* is different: it keeps the original frame 0 and moves the camera from the source angle to the end angle over a stated window. See [camera-controls.md](camera-controls.md), section 5 ("Angle control", subsection "Static new viewpoint vs. timed orbit").
- **Segment frame lands on a blink**: when an even split grabbed the midpoint at 5.50 s, it caught a half-closed, eyes-rolled frame; moving back 0.07 s to 5.43 s gave clear eyes. Even with a script, look at every segment's first frame by eye: not black, not blinking, not motion-blurred, before any upload.

### 4. Fill in a camera card per shot

For every shot (or every segment of a single take), fill one card. Field definitions and vocabulary live in [camera-controls.md](camera-controls.md); the card itself is:

```text
Shot {id}  {start}-{end} s  (source cut point: {measured | none, single take})
framing:    {shot size and what is in frame; measured head-top / eye-line / shoulder-line % and left/right eye % from the grid}
angle:      {azimuth ±°, elevation ±°, tilt ±°, roll ±°, from the viewer's side, relative to the subject}
position:   {camera height m, horizontal distance m; subject position in frame and relative to the background}
movement:   {locked-off | handheld breathing drift | push/pull | pan/tilt | orbit (start/end azimuth, window)}, and whether camera or subject causes any framing change; "no digital zoom"
lens:       {focal-length feel, e.g. phone front lens ~24mm equivalent; distortion or compression cues}
focus:      {focus target, depth-of-field depth, any rack or focus breathing}
exposure:   {key light direction, color temperature, highlight/shadow placement, grain or ISO feel}
look:       {color balance, contrast, texture, imaging flaws kept on purpose: grain, motion smear, compression}
continuity: {constant anchors, outfit/hair/props state, left/right convention, link to previous and next shot (end frame -> first frame)}
```

Tag each number by provenance, and delete any field you cannot support instead of guessing:

- **[M] measured**: pixels, percentages, seconds, cut points, BPM, read with ffprobe, ffmpeg, the grid or the audio. Name the source (for example "grid_03.png", "scene detect").
- **[E] estimated**: lens mm, camera height and distance in metres, azimuth/elevation/tilt/roll in degrees. These are inferred from perspective cues, not read from the file; say how (for example "door height 2.0 m as scale") and keep them rounded.
- **[R] requested**: a target the user asked for that the source does not show (a new viewpoint, a new lens, a new colour). Not evidence about the source.

Keep the tags on the card for your own diffing; the prompt states the same values plainly, and estimated values are written as a best estimate, never as a reading. The `framing` line carries the Step 2.1 coordinates [M]; `continuity` carries the constant anchor from Step 2.1.

## Step 3: Route by shot type and fill a template

Counterintuitive: a longer prompt is not more faithful.

- For a single-take, face-filling close-up, piling several hundred words of cheek shadow, nose-wing fuzz and a soft sigh sound can approach real footage.
- Moving the same several-hundred-word pore description to a girl-group dance or a cursor-click outfit change pulls all attention into facial micro-texture; the full-body steps shrink and stiffen, and the beat hits are lost.

Routing rule. Length guides are for English prompts and are counted in words (English averages about 6 characters per word including spaces; the character figures are the same ranges for a character counter). They are guides, not quotas: a shorter prompt that keeps every lock, anchor and the negative list is fine, and a template is a maximum you compress by deleting unsupported lines.

| Frame type | Tier | Length guide (English) | Typical scenes |
|---|---|---|---|
| Single take within 10 s, close or extreme close portrait, micro-expression, phone front-camera selfie | Micro-physiology | about 200-600 words (1,200-3,500 characters) | dim-restaurant chin rest, breath on a pillow, in-your-face selfie |
| Full-body hot dance, multi-shot hard cuts, outfit-change product video, anything over 10 s that must be split | Strong-verb | about 85-200 words (500-1,200 characters) per segment | qipao dance, girl-group dance, cursor-triggered triple outfit change |
| Object or product as the hero, no or incidental people | Object variant (template D) | about 70-150 words (400-900 characters) per segment | turntable showcase, unboxing hero shot, product orbit |

Segmentation rules:

- Total duration <= 10.0 s: deliver a single segment.
- Total duration > 10.0 s: prefer splitting at the source's cut points, each segment <= 10.0 s.
- A long single take is split evenly; segment 2 onward continues from the previous segment's generated last frame.
- The "subject and outfit lock" paragraph is reused verbatim across segments, not a word changed.
- Check each segment's first frame by eye: eyes open, sharp, no watermark.

Each segment's prompt gets its camera section from the card: copy framing, angle, position, movement, lens, focus, exposure, look into the camera block of the template (light is stated once, under `exposure`), and copy continuity once into the template's continuity line (anchors plus what the last frame hands to the next segment). See [prompt-templates.md](prompt-templates.md).

## Continuity checks

Run these before delivering, and again on a result when reworking:

1. **Subject lock identical**: the subject-and-outfit paragraph is byte-identical across segments.
2. **Constant anchors present**: every anchor on the card (strap, mole, chain, prop) is named in every segment, and is visible and unchanged at the start and end of each segment and at every seam. Temporary occlusion by hair, a hand, a turn or motion blur is allowed when the source does the same or the action needs it; the anchor must come back in the same place and form, and must never be cropped out, replaced or permanently lost.
3. **Seam match**: the last frame of segment N, measured with the 10% grid, matches segment N+1's declared first frame in framing coordinates, expression, hand position and lighting. Where it does not, rewrite N+1's opening to start from the actual end frame.
4. **Camera card continuity**: between consecutive cards, angle (azimuth, elevation, tilt, roll), position (height, horizontal distance), lens, exposure and look change only where the source changes (at a measured cut) or where a timed orbit says so. No silent change of focal length or color temperature between segments. Elevation must agree with height and horizontal distance (arctan on horizontal distance, arcsin on slant).
5. **Axis and orientation**: left/right stated from the viewer's side in every segment; subject facing direction and screen direction of motion do not flip across a seam unless the source cuts.
6. **Camera vs subject motion**: any framing change the card attributes to the person (not the camera) is written as the person moving; "no digital zoom" present wherever the camera is locked.
7. **Timing**: each segment's timeline runs 0.00 to its end with no gaps, and total segment durations sum to the measured source duration (within one frame).
8. **Audio continuity**: ambient bed, beat (BPM) and mix level declared the same way in every segment so the join is not audible.

## Step 4: Avoid the 5 hard pitfalls

See [pitfalls.md](pitfalls.md).

## Delivery template

### 1. Source breakdown at a glance

- Measured specs: frame size / frame rate / exact duration / audio
- Structure: single take or cut points in seconds
- Replication handles: 3-5 items (coordinates, anchors, beat, light, flaws)
- Camera cards: one per shot or segment
- Stripped: watermark / sticker / hard subtitles / letterbox
- Generator reminders: segmentation plan, quality expectation, sound handling

### 2. Plan A (image-to-video, first-frame driven)

First sentence locks frame 0; give an ASCII-only first-frame path; remind "image first, text second". Use the matching tier template.

### 3. Plan B (text-only / face-swap text-to-video)

Does not depend on the source first frame, so delete the template's frame-0 / uploaded-reference-image sentence and any other mention of an uploaded image, and describe the opening composition in text. Rebuild subject and scene with an 80-120 word English photographic description, then apply the template.

### 4. Clean first-frame image prompt

Give only when the source first frame carries a watermark, sticker, or an original face is needed.

### 5. Final checklist

- [ ] No empty words such as "premium feel", "stunning", "cinematic quality", "full of atmosphere"
- [ ] Timeline runs continuously from 0.00 s to the end of the segment, no gaps
- [ ] Every coordinate, second and BPM has a measurement source; lens, metres and degrees are labelled estimates; new-viewpoint or new-lens values are labelled requested targets
- [ ] Sound layer is written (even silent clips: room tone, breath, no music)
- [ ] Negative list complete
- [ ] Left/right stated "from the viewer's side"
- [ ] Subject paragraph identical across segments
- [ ] First-frame filename is ASCII letters, digits and underscores only
- [ ] A camera card exists for every shot and the prompt's camera section matches it
- [ ] Continuity checks 1-8 above passed
- [ ] Frame 0 matches the card: original frame for the source angle or a timed orbit; a new matching first frame for any static new viewpoint
- [ ] No upload or paid generation has been run without user approval (or an existing authorisation for that specific action)

## 5 abstract terms translated

| Abstract phrase | Executable instruction |
|---|---|
| Premium feel / cinematic quality | 35mm depth-of-field falloff, single-side soft window light, neutral slightly cool white balance, shadows keep detail and light high-ISO grain |
| Full of atmosphere / beautiful and moving | Dusk blue-gray window light layered with a 3200K warm bedside lamp, evening breeze lifting two strands of hair at the cheek, bokeh light spots behind |
| Stunning / delicate features / influencer face | Soft oval face, horizontally wide almond eyes with natural lower-lid fullness, narrow shallow double eyelids, straight narrow nose bridge and thin pale coral lips |
| Fluid motion / strong tension | Real-time 1x speed with no slow motion, weight lands on each stride, crisp stop-beat into a 180-degree turn with hair whip, fast moves with light motion smear |
| Ultra-real 8K / strong realism | Phone front-camera straight-out-of-camera look, light 720p compression feel, visible fine pores at the nose wing, slight handheld breathing drift, no HDR sharpening |

For a term not in the table, break it down the same way: where the light comes from, what color temperature, how long the lens is, how shallow the depth of field, what flaws skin and fabric keep, and what playback speed the motion has.

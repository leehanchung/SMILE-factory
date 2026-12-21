# Prompt Templates

A and B are the two people tiers; C is the clean first-frame image prompt; D is the object/product variant. Pick one by frame type; do not mix. Replace everything inside `{}` with a value you can support: measured (pixels, percentages, seconds, BPM), estimated (lens mm, metres, degrees; write as a best estimate) or requested (a target the user asked for). If you cannot support it, delete the line; do not invent it. Templates are maximal: compress by deleting unsupported or redundant lines and merging short ones, as long as the locks, anchors, timeline, sound layer and negative list survive. Length guides are in the routing table in [workflow.md](workflow.md), Step 3; they are guides, not quotas.

**Plan A (image-to-video)** keeps the opening "Use the uploaded reference image as frame 0" sentence. **Plan B (text-only)** deletes that sentence and any other mention of an uploaded image or frame 0, and instead describes the opening composition in words from the 80-120 word subject and scene description.

The camera section of each template is generated from the shot's camera card (fields: framing, angle, position, movement, lens, focus, exposure, look, continuity; see [workflow.md](workflow.md) and [camera-controls.md](camera-controls.md)). Keep the field names in the prompt as labels so the card and prompt can be diffed. `angle` carries azimuth, elevation, tilt and roll in degrees; `position` carries camera height and horizontal distance in metres. Delete a value you cannot support. Camera-gear and setting cues in a prompt (a focal length such as 50mm, 24fps, a shutter angle) steer the look; they are not guarantees, so judge the result from the frame.

Frame 0 must match the card. A static clip at a new viewpoint needs a new matching first frame, not the original (get approval for any image generation unless already authorised). A timed orbit starts from the original first frame and states the start and end azimuth/elevation with a time window. See [camera-controls.md](camera-controls.md), section 5 ("Angle control", subsection "Static new viewpoint vs. timed orbit").

## A. Micro-physiology tier (close-ups and selfies)

Use for: single take within 10 s, close or extreme close portrait, emotional micro-expression, phone front-camera selfie. Length guide: about 200-600 English words (workflow, Step 3); compress freely.

```text
Use the uploaded reference image as frame 0; lock the subject's bone structure, hair and makeup, clothing, composition, exposure and background layering to it.
Generate a photorealistic single-take video of exactly {exact seconds, <=10.0} seconds, {9:16 vertical}, 24fps. All directions are from the viewer's side.

[Camera card: opening composition and camera]
framing: {shot size}; head-top at {X%} of frame height; eye line between {Y1%} and {Y2%} of frame height; left eye at about {X1%} and right eye at about {X2%} of frame width; shoulder line at {S%} of frame height.
angle: azimuth {±°}, elevation {±°}, tilt {±°}, roll {±°} relative to the face.
position: camera height {m}, horizontal distance {m}; subject placement in frame.
movement: {phone front camera on a fixed mount | handheld with light breathing drift | timed orbit from azimuth {a0}° to {a1}° over {t0}-{t1} s, then hold}; no cuts and no digital zoom for the whole clip. Mid/late shift: {at second T, how head-top and eye line change; state whether the camera physically pushes in or the person moves forward/back}.
lens: {e.g. phone front lens, ~24mm equivalent, mild edge stretch}.
focus: {focus target and depth of field, e.g. eyes sharp, ears and background soft}.
exposure: {the only place for light: key direction and color temperature; highlight and shadow landing spots; phone high-ISO grain in shadows}.
look: {the only place for imaging flaws: color balance and contrast; fast-motion light smear, mild compression}.

[Subject bone structure and skin]
{adult age range, face shape, eye shape and lower-lid fullness, nose bridge, lip color; keep real pores and light shadow noise, no plastic smoothing}.

[Scene layers]
{foreground / midground / background layers and what sits behind the subject; no light or grain here, they live in exposure and look}.

[Second-by-second micro-action timeline]
0.00-{t1} s | {beat name}: {starting gaze target, slight breathing rise and fall, still hold}.
{t1}-{t2} s | {beat name}: {write as eyeballs first -> eyelids half a beat late -> head follows -> hair lags}.
{t2}-{t3} s | {beat name}: {chin rest compression or expression turn; state that blink intervals are uneven}.
{t3}-{dur} s | {closing hold}: {remaining gaze momentum and a steady finish}.

[Sound and continuity]
{ambient bed + foley or soft breath at exact seconds + same-style pure beat, or explicitly no music + no dialogue, no lip sync}.
continuity: {the only continuity line: constant anchors (2-3 details that never change, such as a thin black strap on the left shoulder, a small brown mole on the right cheek, a fine gold collarbone chain), outfit and hair state, left/right convention, and the last-frame state the next shot or segment must start from}.

[Negative list]
No face swap, no facial proportion drift, no over-smoothing, no waxy skin, no extra fingers, no permanent loss or replacement of constant anchors (brief occlusion is fine), no sudden cuts, no digital zoom, no slow motion, no text, no subtitles, no watermark, no logo, no border.
```

## B. Strong-verb tier (full-body dance, multi-shot and segmented clips)

Use for: full-body hot dance, multi-shot hard cuts, outfit-change product videos, and any long clip that must be split and chained beyond 10 s. Length guide: about 85-200 English words per segment (workflow, Step 3); compress freely, and spend the weight on limb action and cut rhythm.

```text
Use the uploaded reference image as frame 0; keep the subject, outfit, camera setup and scene highly consistent.
(From segment 2 on, add this sentence: This is segment {n} of the full clip, {seg_dur} seconds, and strictly continues the same person, clothing, hairstyle, scene and light from the previous segment; the action timeline starts at 0.00 s.)
Generate a {duration, <=10.0} s, {9:16 vertical}, 24fps {fixed-camera full-body real-footage | multi-shot beat-cut} clip. Left and right are from the viewer's side.

[Subject and constant lock]
{appearance, hairstyle, outfit fit and fabric; in multi-segment clips reuse this paragraph verbatim in every segment}.

[Scene]
{location and clean background props only; light and grain are stated once, under exposure and look}.

[Camera card and edit logic]
framing: {shot size; full-body shots state head-top and soles fully in frame, feet not cropped}.
angle: azimuth {±°}, elevation {±°}, tilt {±°}, roll {±°}.
position: camera height {m}, horizontal distance {m}; subject floor position.
movement: {single take locked-off | hard cut to close-up at exactly X.XX s | timed orbit azimuth {a0}° to {a1}° over {t0}-{t1} s, then hold}; real-time 1x speed, no slow motion; no digital zoom.
lens: {focal-length feel and distortion cue}.
focus: {focus target and depth of field}.
exposure: {the only place for light: key direction, color temperature, highlight and shadow placement}.
look: {color balance, phone-straight-out-of-camera grain, light motion blur, no studio retouching}.
continuity: {the only continuity line: 2 constant anchors (worded identically in every segment; brief occlusion in motion is fine), outfit state, what the last frame hands to the next segment}.

[Segment beat timeline]
- 0.00-{t1} s: {strong verbs for weight shift, arm/waist/hip/step path and gaze}.
- {t1}-{t2} s: {core beat-hit burst, turn with hair whip, or cut with outfit change}.
- {t2}-{t3} s: {inertial settle, hem and hair following through}.
- {t3}-{dur} s: {held pose and expression finish}.

[Sound and rhythm]
{specific ambient bed + exact-second click/footstep foley + genre and measured BPM (e.g. 120 BPM electronic beat) + no dialogue}.

[Negative list]
No face swap, no extra fingers, no limb clipping, no foot sliding, no head or feet cropped, no teleporting props, no extra mirror duplicates in the background, no abnormal garment deformation, no over-smoothing, no slow motion, no text, no subtitles, no watermark, no logo.
```

## C. Clean first-frame image prompt (optional)

When the source first frame has stickers or a watermark, an original face is wanted, or a static clip needs a new viewpoint, first generate a clean first frame from an 80-120 word English photographic description (or edit the source frame), then return to the image-to-video flow of A or B. For a new viewpoint, include the card's azimuth, elevation, tilt, height and horizontal distance. Running an image generator is a quota or paid step: get user approval first, unless the user has already authorised that specific action.

```text
Photorealistic vertical portrait, {age range} {gender}, {face shape and features}, {hair style and length}, wearing {garment, fabric, fit}, {2 fixed details}. Standing/sitting in {location}, {background elements}, {key light direction and color temperature}, {camera: phone front lens, 24mm equivalent}, {skin texture with visible pores}, {mild sensor noise}, no text, no watermark, no logo, no border. Aspect ratio 9:16.
```

After generation, inspect it by eye: clean face, no sticker residue, no extra fingers, and head-top and eye-line positions close to the card (the source frame 0, or the new-viewpoint card). Then upload (with approval, unless already authorised).

## D. Object / product variant (concise)

Use for: a product, prop or other object as the hero, with no or incidental people. It reuses template B's structure (strong verbs, short) and replaces the subject lock with object anchors. Length guide: about 70-150 English words per segment; compress freely.

```text
Use the uploaded reference image as frame 0; keep the object's shape, colour, finish and scale unchanged.
Generate a {duration, <=10.0} s, {9:16 | 16:9}, 24fps product clip. Left and right are from the viewer's side.

[Object lock, reuse verbatim in every segment]
{object name}, {silhouette and proportions with one size cue (measured or labelled estimate), e.g. 18 cm tall}, {material and finish, e.g. brushed aluminium, matte}, {colour with hex or palette id}.
anchors: {3 never-change details: label or logo position and size as in the reference, a seam or hinge, a cap/button/port placement}.

[Stage and light]
{surface and backdrop}; key {side, height, colour temperature}; {reflection and shadow behaviour: soft contact shadow, one controlled highlight line along the edge}.

[Camera card]
framing: {object height as % of frame height; centred or at X% of frame width}.
angle: azimuth {±°}, elevation {±°}, tilt {±°}, roll 0°.
position: camera height {m}, horizontal distance {m}.
movement: {locked-off | slow dolly | timed orbit azimuth {a0}° to {a1}° over {t0}-{t1} s, then hold}. Say who moves: the camera orbits, or the object rotates on a turntable (then the light stays fixed relative to the camera, not the room).
lens: {e.g. 85mm equivalent for flat, compressed product shapes; 35mm for context}; focus on {front edge | label}.
look: {palette id, grain, highlight roll-off}.

[Beat timeline]
0.00-{t1} s: {object enters or sits still, light settles}.
{t1}-{t2} s: {the one hero move: rotate, open, slide in, light sweep}.
{t2}-{dur} s: {hold on the hero angle}.

[Sound]
{room tone, one foley hit at an exact second, or no music}.

[Negative list]
No shape or proportion drift, no morphing or re-lettered label text, no invented logo or brand mark, no extra buttons, ports or parts, no colour or finish shift, no scale change against the hand or surface, no floating or sliding on the surface, no fingers clipping through the object, no rig, lights or camera reflected in the surface, no text overlay, no watermark, no slow motion.
```

Notes:

- Keep the object's own printed label as shown in the reference; name its position and size, and don't ask the model to write new text. Where the label must be exact, add it in post.
- Reflective or transparent objects invite drift: fix one highlight line and one reflection source, and delete a mirror or glass backdrop.
- Orbit rules from camera-controls.md apply: shorter arcs (≤45°), and the unseen back of the object needs its own reference image.

## Fill order

1. Fill duration and aspect ratio first; if either is wrong the whole clip is wasted.
2. Then the camera card coordinates and constant anchors; these are the main anti-drift lock.
3. Then scene, light and imaging flaws.
4. Last, the timeline, segmented by real beats, not evenly.
5. Keep the negative list verbatim and add two or three subject-specific items.

# Camera controls

Use this reference to write the camera, lens and look sections of a Muse prompt, and to change one camera variable (usually the angle) without disturbing the rest. It extends the camera and "scene, light and real imaging flaws" blocks of templates A and B in [prompt-templates.md](prompt-templates.md). Keep the base rules: all left/right is from the viewer's side, every number is tagged measured, estimated or requested (or omitted), and one clip is at most 10.0 seconds.

Labels used below:

- **[Post]** = an idea or data point taken from the X post, restated here in our own words.
- **[Added]** = practical additions that are not in the post.
- **Style cue** = steers the look. It is not a guarantee of the output.
- **Checkable target** = a placement or timing you can verify in the result by eye. Gear names, focal lengths, frame rates and shutter angles are never checkable settings; they are cues.

## 1. Source: the X post

Idea source: [@Call_sLy31's post on why AI video looks fake even in HD](https://x.com/Call_sLy31/status/2134597610761805880). The post is in Chinese and comes with a 10-second demo (1216x672) that, per its author, used no reference images. This section is a short English summary written for this skill. It is not a translation, and the example prompt below is original. Credit and licensing are in [ATTRIBUTION.md](../ATTRIBUTION.md); this post is a separate source from the MIT-licensed upstream skill.

### Core idea [Post]

- A prompt that describes a flawless picture reads as fake. A prompt that describes a real shoot reads as believable.
- Real footage has lens falloff, motion blur, skin texture, uneven light and a camera with weight.
- Write about the camera, optics, colour, composition and movement. Don't stack adjectives such as "cinematic, 8K, ultra realistic".

### Camera system cues [Post]

| Cue | Effect it is meant to steer |
|---|---|
| ARRI Alexa Mini LF | natural skin tones, gentle highlights |
| Cooke Panchro/i Classic | warm, slightly vintage rendering |
| Black Pro-Mist 1/8 (1/4 for stronger) | softened highlights and edges |
| Kodak Vision3 | motion-picture film colour |
| 24fps, 180° shutter | natural motion blur |

Treat the gear names as shorthand. What counts is the visual effect you describe.

### Focal length and spatial feel [Post]

| Focal length | Look |
|---|---|
| 24mm | camera close in; near things large, far things small; space stretches back |
| 35mm | subject and surroundings in balance; everyday storytelling |
| 50mm | natural proportions; medium shots of a person |
| 85mm | intimate, soft background; emotion on the face |
| 100mm+ | camera far away; background looks larger and compressed |

A bare focal-length number is not enough. Say where the camera stands and what spatial relationship the frame should show.

### Deliberate imperfection [Post]

The post names these as the most skipped step. Terms it uses as cues: highlight roll-off, highlight bloom, fine film grain, slight lens aberration, natural motion blur, slight lens breathing, restrained sharpening, localised overexposure. The goal is the character of a real optical system, not a blurry picture.

### Physics [Post]

- Distant things lose contrast and saturation (atmospheric perspective).
- Skin shows pores, fine hair and subtle colour variation, not a plastic surface.
- Clothing has weight, hair has inertia, walking shifts weight.
- The camera has mass; it should not float like a ghost.

### Colour and reference roles [Post]

- To hit a colour target, take footage with the colour you want and extract a palette from it.
- Keep one palette card for the whole film: main, secondary, shadow and highlight colours. Don't let each shot improvise.
- Give each reference one job: a face asset for identity, a full-body asset for build, a scene asset for space, the palette card for colour.

### Example prompt (original wording, built on the settings above) [Added]

> Photographed as if on a large-format digital cinema camera with vintage-style spherical lenses: 50mm, T2.8, light diffusion filter at 1/8 strength, 24fps, 180° shutter, warm film-print colour. Highlights roll off softly with a faint bloom near the lamp, fine grain sits in the shadows, edges show a trace of lens aberration, background haze lowers contrast with distance, skin keeps pores and fine hair, and moving limbs carry natural blur.

### Settings table [Post data, our classification]

| Setting | Value in post | Class |
|---|---|---|
| Camera body | ARRI Alexa Mini LF | style cue |
| Lens set | Cooke Panchro/i Classic | style cue |
| Focal length | 50mm | style cue (steers field of view and compression; check it in the frame) |
| Aperture | T2.8 | style cue (steers depth of field) |
| Filter | Black Pro-Mist 1/8 (1/4 for stronger) | style cue |
| Frame rate | 24fps | style cue for motion cadence; the delivered rate is a platform fact (below) |
| Shutter angle | 180° | style cue (steers blur amount) |
| Colour | Kodak Vision3 | style cue |

Every row is a cue in the prompt. None of them is a guarantee, and none can be read back from the output as a setting.

### Style cues vs guarantees [Added]

The post does not say which items the model obeys. Treat them as follows, and verify in the output:

- **Style cues (the model may not reproduce the real hardware):** camera body, lens set, filter, film stock, and every "imperfection" term. They bias texture, warmth and highlight softness. They cannot be checked from the frame. Don't promise the client "shot on Alexa".
- **Checkable in the result:** duration, aspect ratio, subject position in frame, camera position and angle (judged by eye against the card), movement start and end, and which side the light is on. These are targets you verify; the numbers behind them (metres, degrees) remain estimates. A focal length such as 50mm is a style cue; what you check is the resulting field of view and background compression (section 4).
- **Platform facts:** Muse's native output is 720p / 24fps ([pitfalls.md](pitfalls.md)). "24fps" in the prompt is a cue for motion cadence. It does not change the delivered frame rate. Re-check this before each job.
- The post's demo is a single 10-second text-to-video clip with no reference images. It shows a style result, not a replica workflow, and it does not show that these cues keep identity or composition. For replicas, keep the first-frame lock.

### Original vs. added

- Everything marked [Post] is the post's idea or data, restated in our words.
- Sections 2–11 are additions. Where they use the post's items (lens, shutter, colour roles), the post is the source of the idea only.

## 2. Per-shot camera card [Added]

Fill one card per shot. Reuse it as the "camera and look" block in template A or B. Tag each number by provenance and omit any line you cannot support. Do not invent values.

- **[M] measured**: pixels, percentages, times, cut points, BPM, read with ffprobe, ffmpeg, the grid or the audio (name the source).
- **[E] estimated**: lens mm, metres, degrees (azimuth, elevation, tilt, roll), inferred from perspective cues such as a door height; keep them rounded and say how you got them.
- **[R] requested**: a target the user asked for that the source does not show (a new viewpoint, a new lens).

The tags live on the card. In the prompt, write the values plainly; an estimate reads as "about 1.2 m", never as a reading. Only the [M] items are evidence about the source.

```text
Shot id:        {S1}   Duration: {t0.00–t10.00}   Aspect/fps: {9:16, 24fps}
Framing:        {shot size, subject % of frame height, head/eye-line %, headroom, lead room}
Angle:          {azimuth ±°, elevation ±°, tilt ±°, roll ±°}  (viewer's side, relative to subject)
Position:       {camera height m, horizontal distance m, subject blocking + facing}
Movement:       {static | handheld drift | push-in | pan | dolly | orbit}; start {t}, end {t}, start/end framing; for an orbit, start/end azimuth
Lens:           {focal length mm equivalent, aperture, rough focus distance}
Focus:          {focus target, depth of field, rack-focus time if any}
Exposure:       {key side + colour temperature, shutter angle, highlight policy, grain}
Look:           {palette card id, optics cues, imperfections}
Continuity:     {locked anchors, what must not change from the previous shot}
```

Field notes:

- **Framing** — Use percentages, as in the Step 2 grid reading in [workflow.md](workflow.md): head top at X% of frame height, eye line at Y1–Y2%, shoulder line at S%.
- **Angle** — Never write only "low angle". Give azimuth, elevation, tilt and roll in degrees and say which way. Tilt is the lens pitch; when the lens is aimed at the target, tilt = −elevation.
- **Position** — Camera height and horizontal distance carry the perspective (see section 4, "Lens vs. perspective"). A focal length with no distance is incomplete.
- **Movement** — Say whether the camera moves, or the person moves, or both.
- **Exposure and look** — Shutter, key light, colour and imperfections (sections 7–8).
- **Continuity** — The list of things you copy unchanged between shots and between edits.

## 3. Definitions [Added]

### Azimuth

Horizontal angle of the camera around the subject. 0° = directly in front of the subject's face (front view). Positive = camera moves to the **viewer's right** of the subject (the subject's left side shows more). 90° = side profile, 180° = behind. Always say whether you mean "the subject's left" or "the viewer's left" and use the viewer's side as the default, like the templates. Example: "camera azimuth +30°, viewer's right of front".

### Elevation

Vertical angle of the line from the subject's target point (eyes, face centre, product centre) to the camera. 0° = level. Positive = camera above looking down (e.g. +20° high angle). Negative = camera below looking up (e.g. −15° low angle). Elevation describes where the camera stands relative to the subject. It is not the lens pitch (tilt).

### Tilt

Pitch of the lens axis relative to the horizon. 0° = lens level, negative = pointing down, positive = pointing up. When the subject is centred and the lens is aimed at it, tilt = −elevation (camera +14° above looking down has tilt −14°). Tilt differs from −elevation when the subject sits off-centre in frame: then the framing percentages, not elevation, tell you where the subject lands. State both when the subject is not centred.

### Roll

Rotation of the frame around the lens axis (Dutch tilt). 0° = horizon level. Give small values (±2–5°) for subtle unease. Large roll bends the horizon and the model may also tilt the subject. Write "horizon level, roll 0°" when you want it locked.

### Camera height and distance

- Height: lens above ground, in metres (e.g. 1.5 m chest/eye height, 0.3 m ground level, 2.2 m high).
- Distance: by default the **horizontal** distance on the ground plane from the lens to the subject's target point, in metres (e.g. 0.4 m for a phone selfie, 2.0 m for a medium shot). If you measured along the line of sight instead (slant distance), say "slant".
- Elevation follows from height and distance, so use the matching formula:
  - horizontal distance d: elevation = arctan((camera height − target height) / d). Camera 2.0 m high, face target at 1.6 m, d = 2.0 m → arctan(0.4/2.0) ≈ +11.3°.
  - slant distance s: elevation = arcsin((camera height − target height) / s). The same camera at s = 2.04 m → arcsin(0.4/2.04) ≈ +11.3°.
  - Never put a slant distance into the arctan formula; it understates the angle.
- Changing elevation while "keeping the distance" changes the slant length slightly. Keep the horizontal distance fixed unless you mean to change the subject size.

### Blocking

Where the subject and other items stand and which way each faces. Blocking is separate from the camera. State it as positions in the frame and in the room (e.g. "subject frame-left at 35% of width, facing viewer's right, 3/4 turn; window behind and right").

### Axis and eyeline

- **Axis (180° line):** the line through two interacting subjects, or along a subject's motion direction. Keep the camera on one side of it for the whole shot sequence. If a cut crosses the line, left and right swap. Check this before every angle change.
- **Eyeline:** the direction the subject looks. Keep it consistent between shots: if the subject looks toward the viewer's right in shot 1, don't flip to the left in shot 2 unless you intend a turn. Write the gaze target ("looks at a point just right of the lens, about 10° off axis").

### Movement start and end timing

Write movement as a start state, an end state and a time window:

```text
Camera pushes in from 0.00 s to 6.50 s: start = medium shot, head top at 12% frame height; end = close-up, head top at 4%; holds still 6.50–10.00 s.
```

Give each move its own window, say whether the move is the camera's or the person's, and write an explicit hold at the end. Don't write "slowly pushes in" with no times.

## 4. Lens vs. perspective [Added]

Source of the idea: the post's focal-length point (lens plus camera position).

- **Perspective** (how big near things are against far things, how parallel lines converge) is set by the camera **distance**, not by focal length.
- **Focal length** sets the **field of view**, which sets how much you see and how big the subject is at that distance.
- Practical rule: to keep the same subject size while changing focal length, move the camera. Longer lens + farther camera = compressed look. Shorter lens + closer camera = stretched, wide look. This is the "24mm close vs. 100mm+ far" contrast from the post.
- Changing only the focal-length number and keeping the same camera distance changes the crop, not the perspective. Models often fake the rest, so state both numbers.
- Approx. subject-size match: size ∝ focal length / distance. 85mm at 3.4 m ≈ 50mm at 2.0 m, in subject size. The background looks more compressed at 85mm.
- Say the lens in "mm, full-frame equivalent". For phone selfies write "24mm equivalent, 0.4–0.6 m", as template C in [prompt-templates.md](prompt-templates.md) does.
- Aperture affects depth of field only. Don't expect an aperture value alone to fix background blur. Add "background separated, soft, subject's eyes sharp".

## 5. Angle control [Added]

Write the angle as numbers plus a plain-language check.

| Look | Azimuth | Elevation | Typical use |
|---|---|---|---|
| Frontal | 0° | 0° | ID-like, selfie |
| 3/4 view | ±30–45° | 0° to +10° | portrait, most flattering |
| Profile | ±90° | 0° | silhouette, side action |
| High angle | any | +20° to +45° | smaller, vulnerable |
| Low angle | any | −10° to −30° | larger, powerful |
| Dutch | any | any | roll ±5–15° |

Rules:

- Change one of azimuth, elevation, roll, distance per iteration. Changing two at once makes it unclear which one broke the output.
- For a large change (azimuth beyond about 45°), the model has to invent the unseen side of the face and clothes. Supply a reference of the new side if you have one, or split into two small steps.
- When the azimuth changes, restate the light (section 7) and the background. Parallax moves everything behind the subject: with the camera moved to the viewer's right, a right-hand background object slides farther right and a left-hand one slides in behind the subject. Section 9 shows this in a worked example.
- Keep the subject's facing as a separate field. "Camera moves right 30°" and "subject turns left 30°" look similar in the frame but differ in the background and light.

### Static new viewpoint vs. timed orbit [Added]

These are two different jobs, and they need different frame 0.

| | Static new viewpoint | Timed orbit |
|---|---|---|
| What the clip shows | the same moment from a fixed camera at a new azimuth/elevation | the camera travels, e.g. azimuth 0° → +30° over a stated window |
| Frame 0 | must show the **new** viewpoint (a new matching first frame) | the **original** first frame, unchanged |
| Original first frame usable? | no: it would lock the old angle in frame 0 and the model either snaps to it or blends the two | yes, it is exactly the start state |
| Card fields | one azimuth/elevation/tilt/height/distance set, `static, no orbit` | start set and end set, time window, end hold; azimuth is the only field that changes unless stated |

Rules:

- **Static new viewpoint:** get a first frame that matches the new card (same subject, outfit, light, lens and distance; new azimuth/elevation/tilt/height). Sources: a real frame from that angle, an image edit or generation, or Plan B text-to-video when no matching frame exists. Generating or editing an image is a quota or paid step: ask first, unless the user has already authorised that specific action. Inspect the new frame against the card before using it (same checks as the continuity list), then do image-to-video from it.
- **Timed orbit:** keep the original first frame, write the start and end sets, the window (e.g. 0.00–6.00 s) and a hold. State who moves: the camera orbits, the subject does not turn, and the key light stays fixed in the world (section 7). Orbits beyond about 45° ask the model to invent the unseen side; use shorter arcs or add a side reference.
- Don't mix them. "Static, azimuth +30°" with the original frame 0 is a contradiction; so is "orbit" with a new-angle frame 0 unless the card says the orbit starts from +30°.

## 6. Reference roles and iterations [Added]

Source of the idea: the post's reference-roles point (each reference does one job).

| Reference | Locks | Does not lock |
|---|---|---|
| First frame (frame 0) | composition, pose, exposure, background layers | motion, later camera |
| Face asset | identity | angle, light |
| Full-body asset | build, proportions, outfit | camera |
| Scene asset | room layout, props, geometry | where the camera stands |
| Palette card | main / secondary / shadow / highlight colours | contrast, light direction |
| Angle/layout sketch | camera position and blocking | texture, identity |

Rules:

- State in the prompt what each reference is for. Don't let two references compete for the same job.
- Platform constraints still apply: ASCII-only reference filenames and image-before-text upload order ([pitfalls.md](pitfalls.md)). Re-check the reference count and size limits before each job.
- Iterate one variable at a time. Keep a log: version, the single field changed, result, keep/discard. Start from the best version, not the last one.
- Fix the seed or settings if the platform exposes them. If not, expect variation and compare at least 2–3 takes before blaming the prompt.

## 7. Exposure, shutter and lighting [Added]

### Shutter math

Exposure time per frame = (shutter angle / 360) × (1 / fps).

- 24fps, 180° → (180/360) × (1/24) = 1/48 s. This is the post's "natural motion blur" setting.
- 24fps, 90° → 1/96 s: crisper, choppier movement.
- 24fps, 270° → 1/32 s: smearier.
- 24fps, 360° → 1/24 s: very smeared.

State shutter as a cue: "180° shutter, natural motion blur on fast limbs, face sharp when still". It is not guaranteed that the model computes real blur from the number. Verify on fast motion.

### Lighting

- Name the key light side, height and colour temperature (e.g. "key from viewer's left, 45° up, ~5600K daylight, soft").
- Name fill and shadow behaviour ("shadow side lifted to about 1.5 stops under key") or leave it at "soft falloff".
- Add practicals (lamps, screens) with colour and side.
- **Light must stay fixed in world space when the camera moves.** If the camera moves to the viewer's right, a left-side key stays at its window, so it becomes more side-on to the new lens axis (it was 45° off axis; with the camera at +30° it is about 75° off axis). If you state the key as "on viewer's left" and then change azimuth, the light direction is now wrong. Rewrite it relative to the new frame.
- Highlight policy: "highlights roll off softly, no clipped skin" is the post's roll-off idea, and "local natural overexposure" is allowed only at the window or lamp.

## 8. Look and imperfection [Added]

- Put the post's imperfection list into one line in the look block and don't repeat it per paragraph. Repeating adds weight without adding information.
- Keep the physics rules from the post (physics list in section 1) in the continuity block when the shot has people: hair inertia, clothing weight, weight shift, camera weight (handheld sway, not ghost float).
- Use the palette card id in every shot of a series, and don't re-describe colours differently per shot.
- Do not over-stack: the templates note that long prompts hurt full-body action clips. Imperfection terms go in one line.

## 9. Worked example: change the azimuth, keep everything else [Added]

Goal: the original shot is a front, eye-level medium close-up of a woman at a desk. The client **requests** [R] the same moment from a **static** camera 30° to the viewer's right. Only the azimuth changes: elevation, tilt, roll, camera height, horizontal distance and lens stay as they are. This is a static new viewpoint (section 5), so it needs a new matching first frame. Light, background, wardrobe, timing and colour must carry through to the final prompt, which is why Steps 2 and 5 restate them.

### Original card (S1)

Tags: [M] measured from the source frames, [E] estimated from perspective cues (the desk and a 2.0 m door frame gave the scale), [R] requested.

```text
Shot id: S1   Duration: 0.00–8.00 s [M]   9:16, 24fps
Framing: medium close-up, head top at 10% of frame height, eye line at 28–31%, shoulder line at 55% [M]
Angle: azimuth 0°, elevation 0°, tilt 0°, roll 0° [E]
Position: camera height 1.2 m, horizontal distance 1.6 m, face target at 1.2 m [E]; subject centred, facing the lens, seated; background: pale wall, a bookshelf at the viewer's right (about 72–96% of frame width) and a framed print at the viewer's left (about 6–20%) [M]
Movement: static tripod, no digital zoom [M]
Lens: about 50mm equivalent, T2.8 look, focus on eyes [E]
Focus: eyes sharp, background soft
Exposure: key from a window off-frame on the viewer's left, about 45° azimuth, 5600K soft, falling on her right cheek [E]; 180° shutter look
Look: palette card P1, soft highlight roll-off, fine grain
Continuity: black choker, small brown mole on her right cheek (viewer's left of the face), mug on the desk at viewer's right
```

### Step 1: change only the azimuth

```text
Angle: azimuth +30° [R] (camera on the viewer's right of the subject), elevation 0°, tilt 0°, roll 0°
Position: camera height 1.2 m, horizontal distance 1.6 m (both unchanged)
```

Check: the camera height still equals the face-target height, so elevation = arctan(0 / 1.6) = 0° and tilt stays 0°. Nothing else needs recomputing. If you later change height, distance or elevation, recompute the others (arctan on horizontal distance, arcsin on slant).

### Step 2: update the fields that depend on the azimuth

Changing the azimuth makes these fields wrong if left alone:

- Subject facing: she still faces the original lens position, so from the new camera she is turned about 30°. Write "subject keeps facing the original lens position" or say she now faces the new camera. Choose and write it.
- Visible side: with the camera on the viewer's right, the **subject's left cheek** shows more, and her right cheek turns away from the lens.
- Key light: the key is fixed at the left window (−45° azimuth in the room). With the camera at +30° it is now about 75° off the lens axis, so the key is **more side-on**, not more frontal. It still falls on her right cheek (turned away), so the visible left cheek is on the shadow side. Write "key from the same off-frame left window, now side-on (about 75° off axis), 5600K soft, visible cheek lifted about 1.5 stops" or the face goes dark.
- Background (parallax): the camera moved right and looks back toward the left, so everything behind her slides to the right in frame relative to her. The bookshelf that stood at the viewer's right moves **farther right** and may be partly cut by the right edge. The framed print, earlier at the viewer's left, now sits **behind her** head and shoulder. The strip at the left edge shows wall that the original frame never showed; say it is plain wall, or supply a scene reference. The window stays off-frame and does not backlight her.
- Framing percentages: height, distance and lens are unchanged, so head top and eye line stay near 10% and 28–31%. The horizontal positions of her features shift because she is seen turned. Re-measure them on the new first frame.

### Step 3: copy the locked fields unchanged

Lens (about 50mm equivalent, T2.8 look), height (1.2 m), horizontal distance (1.6 m), elevation, tilt, roll, shutter look (180°), palette (P1), look line, and the continuity anchors, copied word for word.

### Step 4: get the matching first frame

The original S1 frame 0 shows the old angle, so don't use it for a static +30° clip. Make or find a first frame that matches the new card: same woman, choker, mole, mug, window light and lens, camera at azimuth +30°, with the bookshelf farther right and the print behind her. Image generation or editing is a quota or paid step; ask first unless the user has already authorised that action. Compare the new frame with the card before using it. If no matching frame is available, use Plan B (text-to-video; no frame-0 sentence) and say that the first-frame lock is gone.

If the client instead wants the move itself, write a timed orbit that starts from the original S1 frame 0: azimuth 0° → +30° over 0.00–6.00 s, then hold to 8.00 s, with everything else unchanged. The camera moves and she does not turn. The key stays at the window, and during the orbit the bookshelf slides right and the print slides in behind her.

### Step 5: the final prompt block (light and background carried through)

```text
Same shot as S1 except: static camera at azimuth +30° to the viewer's right of her; elevation 0°, tilt 0°, roll 0°, camera height 1.2 m, horizontal distance 1.6 m (unchanged). Everything else is unchanged: about 50mm-equivalent look, palette P1, black choker, brown mole on her right cheek (turned away, foreshortened), mug on the desk at the viewer's right.
Light: the same off-frame window on the viewer's left, 5600K soft, now about 75° off the lens axis; it rakes across her right cheek, and her visible left cheek is on the shadow side, lifted about 1.5 stops.
Background: the bookshelf that stood at the viewer's right is now farther right in frame, partly cut by the right edge; the framed print that stood at the viewer's left now sits behind her head and shoulder; plain wall continues at the left edge; the window stays out of frame.
```

### Step 6: verify

Compare against S1: subject size is similar (same horizontal distance and lens), the horizon is level and her eye line is still at about 28–31%, her left cheek shows more, the right-cheek mole is foreshortened but still visible (if it vanishes, the step is too large), the choker is unchanged, the key still comes from the same window and the visible cheek is not crushed to black, the bookshelf has moved right and the print is behind her, and the mug is still on the desk. Log the result and change only the next single field.

## 10. Troubleshooting drift [Added]

| Symptom | Likely cause | Fix |
|---|---|---|
| Subject looks bigger or smaller after the angle change | changed distance or focal length by accident | restate lens and distance, change only azimuth/elevation |
| Face changes identity after a large turn | model invents the hidden side | add a face reference for that side; use smaller steps (≤30° each) |
| Light seems to move with the camera | key written relative to the frame | rewrite key as a world position, then convert to the new frame |
| Background perspective stretches | wide lens at a close distance | raise the mm and move the camera back, state both |
| Horizon tilts | roll unspecified | write "roll 0°, horizon level" |
| Camera floats like a ghost | no weight or support described | state the support (tripod, handheld sway amplitude, dolly) |
| Push-in never ends or drifts through the clip | start/end timing missing | write start and end framing with times and an end hold |
| The model pushes in or zooms when you wanted a static shot | movement not forbidden | write "static, no digital zoom, no push" |
| Left/right swap after an edit | axis crossed, or viewer's vs. subject's side mixed | state the viewer's side, check the 180° line |
| Eyeline jumps between shots | gaze target not written | write the gaze target and its angle from the lens |
| Colours differ between shots | palette described per shot | use one palette card id, same wording |
| Over-soft or "dreamy" look | filter and bloom terms too strong | use 1/8 Pro-Mist, restrained wording, fewer imperfection terms |
| Plastic skin despite the post's cues | style cue does not guarantee texture | add the pore, fine hair, subsurface wording once, keep the face reference |
| Static new-angle clip snaps back to the old angle or blends two views | original first frame used as frame 0 | make a first frame that matches the new card, or switch to a timed orbit from the original |
| Quality capped at 720p | platform limit | evaluate at native 720p/24fps; upscale in post ([pitfalls.md](pitfalls.md), pitfall 4) |

Procedure when output drifts: (1) compare with the previous good take field by field, (2) find the first field that differs, (3) restate it with numbers, (4) re-run with a single change. If three runs fail, shorten the angle step or add a reference.

## 11. Checklist before sending [Added]

- [ ] One card per shot; every line is tagged measured, estimated or requested, or deleted.
- [ ] Azimuth, elevation, tilt, roll in degrees, from the viewer's side.
- [ ] Camera height and horizontal distance given, consistent with the elevation (arctan on horizontal distance, arcsin on slant).
- [ ] Static new viewpoint: frame 0 matches the new card (new first frame made or found, with approval where needed). Timed orbit: frame 0 is the original and the start/end sets and window are written.
- [ ] Focal length plus distance (not mm alone).
- [ ] Movement has a start state, end state, time window and an end hold.
- [ ] Key light is written as a world position and re-converted after any angle change.
- [ ] Numbers tagged measured, estimated or requested; 50mm, 24fps and 180° written as cues (a look), and the platform limit noted.
- [ ] After any azimuth change, light and background restated in the final prompt (parallax).
- [ ] One palette card; each reference has one role.
- [ ] Changed one variable since the last take; the log is updated.
- [ ] Gear names are treated as style cues, and nothing promises the hardware.
- [ ] Source link kept: https://x.com/Call_sLy31/status/2134597610761805880

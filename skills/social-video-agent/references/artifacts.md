# Artifacts

Everything the pipeline produces is JSON with a `schema_version`, validated on
read. A malformed artifact fails immediately and names the offending field
rather than reaching ffmpeg.

## Workspace layout

```
edit/
  workflow-state.json     persistent stage/model handoff state
  context/
    project-context.json  structured project facts and decisions
    project-context.md    compact human-readable summary
    context-sources.json  ranked source paths, confidence, fingerprints
  context/brief.json      the montage brief, parsed (`brief import`)
  project.md              your notes and the user's standing preferences
  source-manifest.json    what the sources are, probed
  transcripts/            canonical transcript per source
  takes-packed.md         the compact view you read
  analysis/               scene detection
  candidates/             candidates.json, shorts.json, one workspace per short
  edit-plan.json          editorial intent
  edl.json                exact ranges and render instructions
  motion-plan.json        intentional Remotion motion-design layer
  brand-contract.json     compiled executable project branding
  qa-editorial.json       mandatory supervising-editor decision
  captions/               caption data, .srt, and .ass
  visuals.json            provenance for every generated plate
  motion-films.json       Claude Motion films specified and segments imported
  analysis/opening-qa.json  measured opening, with .md report and first-frame.png
  cover.json              how the composed cover was built
  publish.json            title, description, hashtags, alt text
  assets/cover.jpg        composed cover still
  assets/generated/       plates drawn by a cloud image model
  assets/motion/          one imported Claude Motion segment per scene
  exports/motion-film/    film specs for a Claude session to author
  previews/preview.mp4    stable preview artifact
  final/final.mp4         approved render; delivered as NAME-FINAL.mp4
  qa/qa-report.json       canonical technical QA report
  qa/qa-brand.json        blocking brand-contract QA
  qa/qa-motion.json       measured motion QA, required at Stage 3 on Remotion
  qa/custom-<id>.mp4      preview of one custom component (`motion custom check`)
  motion/custom/<id>.tsx  components written for this reel (`custom` elements)
  qa/opening-contact-sheet.png
  qa/ending-contact-sheet.png
  cache/                  content-addressed; safe to delete
```

## edit-plan.json — intent

```json
{
  "schema_version": 1,
  "goal": "60 second educational Reel",
  "profile": "educational",
  "strategy": "Open on the claim, drop the setup, end on the example.",
  "style_sources": ["docs/video-guidelines.md", "docs/brandbook.pdf"],
  "user_overrides": ["Make this one faster than the calm project default."],
  "items": [
    {"action": "drop", "source": "talk", "start": 0.0, "end": 12.4,
     "reason": "throat-clearing before the real opening"},
    {"action": "keep", "source": "talk", "start": 12.4, "end": 48.0,
     "beat": "HOOK", "reason": "the claim, cleanly delivered"}
  ],
  "open_questions": ["Should the caveat at 2:10 stay?"]
}
```

`drop` items carve away from the whole source. `keep` items select explicitly
and take precedence when present — use them when assembling from moments rather
than trimming a recording.

Keep items may come from several recordings of the same workspace. Then each
names its `source` and its `order` in the output (items without one keep their
place in the list), and may add:

- `audio_source`, `audio_start`, `audio_end` — all three or none: the words
  come from another recording, under this item's picture (`start`/`end` in
  `source`). The picture is trimmed to the voice, and a voice longer than the
  picture is refused.
- `reframe` — a fixed crop for this item, a `ReframePlan` in source pixels as
  displayed (after the file's rotation), e.g. `{"mode": "manual",
  "crop_width": 1080, "crop_height": 1920, "keyframes": [{"t": 0, "x": 420,
  "y": 0}], "reason": "..."}`.
- `beat` — the scene's name; a `label` with the same text spans that scene.
- `beat_changes` — the scene takes another name inside the item, without
  splitting it: `[{"at_word": "Kasia", "beat": "Odpowiedź Kasi"}]` (the
  word's `occurrence` counted inside the item) or `{"at_source": 12.4, ...}`
  (seconds of the recording heard). `compile` puts each on its range of
  `edl.json`; a word the item does not say, or a moment the edit cuts out, is
  an error.
- `zoom` (1.0–2.0), `speed` (0.25–4) and `grade` — carried onto every range
  the item compiles to. Under an `audio_source`, `speed` retimes only the
  picture: the voice keeps its pace and sets the length.

```json
{"action": "keep", "source": "kubek", "start": 0.0, "end": 3.0, "order": 1,
 "audio_source": "glos", "audio_start": 0.4, "audio_end": 1.9,
 "reason": "the off-screen line over the mug shot"}
```

## edl.json — execution

```json
{
  "schema_version": 1,
  "name": "main",
  "output_width": 1080, "output_height": 1920,
  "default_reframe": "face",
  "ranges": [
    {"source": "talk", "start": 12.44, "end": 47.92,
     "beat": "HOOK", "quote": "the thing nobody tells you is...",
     "reason": "snapped to the start of 'the'; snapped to the end of 'is'",
     "zoom": 1.0, "speed": 1.0, "audio_gain_db": 0.0}
  ],
  "captions": "edit/captions/main.ass"
}
```

Rules that hold:

- `end` must be greater than `start`, and ranges must lie inside the source.
  Both are checked before rendering.
- `audio_track` selects which audio stream to render. It is set from whichever
  track was transcribed; changing one without the other gives you captions for
  audio that is not in the output.
- Range durations are aligned to whole frames at render time, so the output
  length does not drift as cuts accumulate.
- Output dimensions must be even.
- `output_fps: null` selects a compatible social CFR (30, 29.97, 60, or 59.94)
  from the nominal source rate. Phone VFR averages are never copied to output.
- The same EDL renders identically every time.
- `grade` (on a range, or on the EDL for all of them) is a named look:
  `mono`, `mono_contrast`, `shake`, combined with `+`. An unknown name fails
  validation. Both renderers show it: the FFmpeg base draws it and Remotion
  composites over that base.
- `speed` retimes the range's own sound with its picture; a range with a
  separate `audio_source` plays that voice at its natural pace
  (`voice_speed` is 1.0) and lasts as long as it.
- `end_hold` holds the last frame in silence after the last range, for an
  `end_card` with `hold: true`. It is set from the motion plan by `compile`
  and the render; do not write it by hand.

### Separate audio and privacy-safe visual endings

Legacy `source`/`start`/`end` remains valid. A range may instead override
`video_source`, `audio_source`, and their independent start/end values. A hard
`max_visual_source_time` is the privacy stop: the renderer cannot emit a source
frame after it.

When audio outlasts the primary safe image, the EDL must fill the exact gap:

```json
{
  "source": "justyna",
  "start": 0.0,
  "end": 10.86,
  "video_end": 7.10,
  "audio_source": "5",
  "audio_end": 10.86,
  "max_visual_source_time": 7.10,
  "visual_fill_strategy": "secondary_video",
  "secondary_video_source": "safe-broll-2",
  "secondary_video_start": 2.0,
  "secondary_video_end": 5.76,
  "visual_fill_reason": "Continue with approved B-roll after the privacy stop."
}
```

Other explicit values are `end_card` (with `end_card_source/start/end`) and
`intentional_hold` (with `freeze_at` and `freeze_duration`). An unapproved hold
may not exceed `max_static_hold`, which defaults to 0.75 seconds. A longer hold
requires `intentional_hold: true` and a written reason; QA still reports it.
Without a strategy the EDL fails validation instead of extending the last frame.

### Music and effects

`audio_bed` mixes one local track under the edit and `sound_effects` places
individual effects at named moments. Neither needs a licence declaration, and
`music_policy`/`sfx_policy` are not enforced. The bed is ducked by sidechaining the speech into a compressor, and the
mix happens before loudness normalisation. See [audio.md](audio.md).

Edit it by hand freely. Re-render with `social-video-agent render WORKSPACE`.

## motion-plan.json — motion design

The default renderer requires a separate visual plan so effects remain
inspectable and do not leak into editorial decisions:

```json
{
  "schema_version": 1,
  "style": "editorial_clean",
  "accent_color": "#F4C542",
  "text_color": "#FFFFFF",
  "background_color": "#101114",
  "font_family": "Inter",
  "font_path": "/absolute/target-project/assets/fonts/Inter-Regular.ttf",
  "elements": [
    {
      "schema_version": 1,
      "type": "hook",
      "start": 0.2,
      "end": 2.4,
      "text": "Najważniejsza teza",
      "reason": "Make the approved opening understandable without sound."
    }
  ],
  "rationale": "Use the project accent and calm typography; no decorative transitions."
}
```

Allowed element types:

- `hook`, `lower_third`, `callout`, `end_card` — `text`, optional `secondary_text`.
- `quote` — a spoken line as a pull quote; `secondary_text` attributes it.
- `stat` — one figure of at most 12 characters (`73%`, `3x`, `12,5 mln`), counted
  up when it is a number; `secondary_text` says what it measures.
- `list` — two to five `items` of at most 60 characters, revealed in order;
  `position: top` puts it over the upper zone instead of the middle.
- `chapter` — a section title; `secondary_text` is the kicker (`Krok 2`).
- `cta` — one call to action, above the caption area, or with `position:
  top` in the top safe zone.
- `progress` — a thin bar filling across its interval; no text.
- `logo_reveal` — the contract's logo animated in; no text, and it needs
  `logo_file` in the project config.
- `hook_card` — the opening line as a full-frame designed card; starts within
  the first 0.5 s, `text` at most 90 characters.
- `chart` — 2–6 `items` written "Label: number"; bars grow and values count.
- `compare` — exactly 2 `items` written "Label: text" (before/after).
- `steps` — 2–5 numbered `items`, revealed in order; `position: top` as `list`.
- `label` — a scene name, drawn per the contract's `label_style` (`chip` or
  `scene_frame`); never like a caption. In a scene frame its tab must fit the
  frame's width: a long title is drawn smaller, down to 60 %, and refused
  beyond that (80 characters at most in any case).

- `sticker` — `emoji` (in `sticker_allowlist`, optionally `animated_emoji:
  true`) or `image_asset` (PNG, WebP, SVG), 0.6–1.5 s, from 0.3 s, optional
  `at_word` + `occurrence` (+ `word_source` to count one recording's words), `animation`
  (`pop`, `shake`, `pulse`, `drop`), `size_pct`, `x_pct`, `y_pct`.

- `list`, `steps` — optional `item_at_words`: one entry per item, a word or
  `{word, occurrence}`; `compile` and the render set `item_times` (output
  seconds) from the captions. Without it the items are revealed evenly.
- `strike` — `text` and `replacement` (each ≤ 40 characters), `at_word` +
  `occurrence` (the stroke), optional `replace_at_word` + `replace_occurrence`;
  `strike_at`/`replace_at` are set from them. `strike_mark`: `none`,
  `scissors`, `cross`. 1.5–10 s, from 0.3 s, `position` `top` or `center`.
- `bubble` — `text` ≤ 60, `secondary_text` ≤ 40, `variant` `speech`
  (default) or `message`, `tail` (`speaker`, `left`, `right`; speech only),
  `at_word`. 1.2–6 s, from 0.3 s, top only.
- `icon` — `icon` (a Tabler Icons outline name), `at_word`, 0.6–1.2 s,
  `animation: pop`; `size_pct`/`x_pct`/`y_pct` default to 9 / 0.5 / 0.17
  (over the head). Limit per reel: 0 / 2 / 4 by energy.
- `process` — 2–5 `items` of at most 12 characters, optional
  `item_at_words`, `text` (title, ≤ 40), `done_text` (≤ 24). At least 2.5 s,
  top only.
- `kinetic_word` — `text`: one word of at most 12 characters, `at_word`,
  0.8–2.5 s. One per reel; none at `calm`.
- `inset` — `image_asset` (PNG, JPEG, WebP) or `video_asset` (MP4, MOV, M4V,
  WebM) with `source_start`/`source_end`; `rights` (required),
  `child_face_visible` (must be false), `size_pct` (30–90 % of the width),
  `corner_radius`, `position` `top` or `center`, `at_word`. 1.5–8 s.
- `custom` — `component`: the id of `motion/custom/<id>.tsx` in the
  workspace; `at_word`; `position` `top` or `center`; 0.6–8 s. No text of
  its own.

`sensitive_topic: true` on the plan refuses `sticker`, `strike`, `bubble`,
`icon`, `process`, `kinetic_word`, `inset` and `custom`. Every one of them
starts at 0.3 s or later.

`shakes` lists moments the picture shakes: `start`, `end` (0.15–2 s),
`amplitude_pct`, `frequency_hz`, optional `at_word` + `occurrence`, `reason`.

`position` is only accepted by `cta`, `list`, `steps`, `strike`, `bubble`,
`process`, `inset` and `custom`. The plan's colours,
font and style are replaced by the brand contract's at render; the render logs
each value it replaced.

`transitions` lists effects across cuts: `at` (the cut's output time), `style`
(`zoom`, `slide`, `flash`, `light_leak`), `duration` (0.2–0.8 s) and `reason`. How many are
allowed per minute depends on `motion_energy`. `punch_ins` are described in
style.md.

An
`end_card` may add `hold: true` (placed after the last word, the edit extended
by its length in silence; several held cards follow one another, see
motion-design.md), `layout` (`overlay` or
`image_top`), `image_asset` (a local PNG/JPEG/WebP background) and
`image_dim_pct`; no other type may, because a plate behind a hook or callout
covers the person the edit exists for. See
[generated-visuals.md](generated-visuals.md).
Every element has a bounded timeline interval and editorial reason; an element
outside the video duration blocks rendering. An empty list is valid when
restraint is the professional choice. This plan never changes EDL cuts, audio,
privacy stops, or the source files.

`font_path` is optional and points at a local project-owned TTF, OTF, WOFF, or
WOFF2 file (maximum 20 MB). It is copied only into the private Linux render
staging directory, never into this repository or a release artifact. Confirm
that the project's font license permits its intended rendered use.

## Canonical transcript

One shape regardless of which backend produced it. Tokens are `word`,
`spacing` (an explicit timed gap), or `audio_event`. Gaps are materialised even
for providers that do not report them, so phrasing is consistent.

`has_word_timestamps` reports whether word times are genuinely aligned rather
than an even split of a segment. If it is false, do not place cuts from it.

## Captions

`captions/<name>.json` is canonical data; `.srt`, `.vtt` and `.ass` are derived
peers. QA resolves either derived extension back to JSON and fails visibly if
the structured data is missing. `compile` builds one track from every
transcript the plan keeps words from. To fix a misheard word, run `captions fix
-w WORKSPACE --at SECONDS --from OLD --to NEW` and re-render — you do not need
to re-cut. It changes the cue text and its `words`, which the karaoke highlight
draws from, keeps every time, rewrites all four files, sets `corrected` and
records the fix in `fixes`. A later `compile` or opening variant applies the
recorded fixes to the track it rebuilds and names each one that no longer
fits.
Captions are burned last so nothing composites over them.

## brand-contract.json and brand QA

`config validate --workspace WORKSPACE` resolves project config into exact
font/logo paths, `label_style`, `secondary_colour`, caption
colors, box style, margins, size, line/word/character limits, dimensions and
CFR. It refuses a caption geometry whose own text cannot be drawn at the
configured resolution. The EDL records its fingerprint; render manifests record
the style actually applied plus `caption_layout`: the measured box width, the
widest line drawn, the requested and smallest font size, and the cues that were
shrunk, lost text, or gained an ellipsis. `qa/qa-brand.json` compares those
facts and blocks Stage 4 on font, size, color, background, outline, radius,
margin, line/word/character limit, truncation, overflow, logo, resolution, or
aspect mismatch. Accepted deviations remain named warnings rather than
disappearing.

Since 2.10 a render manifest also records `effects_applied` (each picture
effect, with `mask: none` for the ones laid over the whole frame),
`props_applied` (each prop's id, file hash and rights), `hook_title_applied`
and `ending_applied` (`overlay`, `end_card`, `cta` in the last 3 s). Brand QA
checks the contract's `caption_style.mode` against the track
(`caption_mode_phrase`) and `end_style` against `ending_applied`; an
`end_style: overlay` with no ending evidence (the FFmpeg route) fails. The
caption track records `mode`, `step_numbers` and `origin` (`speech`, or
`story` for a text story's sentences).

Captions are never shortened to fit. Cue length is part of the contract, so
rebuild the caption track after changing `max_chars_per_cue`,
`max_words_per_cue` or `font_size_pct`; re-chunking uses the same transcript
and timeline and does not touch the EDL or the cuts.

## candidates.json and shorts.json

For a long recording, `candidates/candidates.json` is the agent-authored
`CandidateSet`: each span with its topic, transcript, editorial scores, reason
and `selected` flag. `shorts create` materialises every selected candidate into
its own workspace under `candidates/<id>/edit` with a single-range EDL and a
copy of the parent's transcripts, and records the result in `shorts.json`. The
scores are judgements, not measurements. See [shorts.md](shorts.md).

## visuals.json, cover.json and publish.json

`visuals.json` records every generated plate: provider, model, the exact prompt
sent, SHA-256, and the consent basis (`project_config` or `explicit_flag`).
`cover.json` records whether the cover was built over a plate, a real frame (and
at which second), or a solid brand colour, plus the font and logo used.
`publish.json` is agent-authored copy validated against the target platforms.
See [publishing.md](publishing.md).

## QA report

Checks carry a severity. `error` blocks delivery, `warning` is worth a look,
`info` is a measurement. `attempt` and `max_attempts` bound the repair loop:
when it is exhausted, report what remains rather than continuing.

`qa/qa-report.json` always records one of `passed`, `passed_with_warnings`, or
`failed`, artifact paths, audio/video timing, full decode, `opens on an image`,
`captions start immediately`, and `ending visual continuity`. The ending check reports the longest near-identical-frame span,
its start/end, and whether the EDL explicitly approved it.

After a Remotion render, `audio/video sync against base` compares the
delivered file with the base render it was composited over (recorded as
`base_render` in `renders/<name>.manifest.json`): RMS envelopes of the sound
in 10 s windows on a 5 ms grid, and frames away from punch-ins, transitions
and full-frame cards. An A/V error beyond 20 ms fails; sound without enough
variation to align on is reported as not measured.

`delivery-manifest.json` items delivered under `--max-size-mb` also carry
`size_limit_bytes`, `video_bitrate_kbps` (unset when the file already fitted)
and `av_error_ms`.

## qa-editorial.json — supervising handoff

Absence is not approval. Write either `{"status":"approved","fixes":[]}` or
`{"status":"changes_requested","fixes":[...]}`. Each fix contains `artifact`
(`edl`, `captions`, or `style`), an exact `path`, replacement `value`, and
`reason`. Missing `artifact` means `edl` for pre-0.4 compatibility. Unknown status, unknown
fields, empty requested changes, or an approval containing fixes are rejected.

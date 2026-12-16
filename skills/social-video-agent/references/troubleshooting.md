# Troubleshooting

Run `social-video-agent doctor` first. It checks ffmpeg and its libraries, Python
packages, fonts and their Unicode coverage, Node, locked Remotion packages,
Chrome Headless Shell, GPU usability, and console encoding. Every failure comes
with what to do about it.

## Common

**Brand config was discovered but the render uses defaults.** Run
`social-video-agent config validate PROJECT --workspace WORKSPACE`, recompile
Stage 2, and confirm `brand-contract.json` exists. An EDL from before 0.4 has no
contract fingerprint and must be recompiled; do not type the project name into
`brand_profile`.

**`config validate` rejects a config that `context inspect` accepted.** The
file predates 0.4, when it was discovery context rather than executable input.
Run `social-video-agent config migrate PROJECT`: it names every field that
still needs a decision and what to write. Descriptive values
(`punch_in_intensity: restrained`) and fractional margins are never converted
automatically, because both change the rendered result. The error names every
field and the full list is in the repository's `docs/migrations/`.

**Configured files are missing.** `config validate` and `workflow init` list
every configured path that is not there in one message, relative to the
project root: the font, title font, logo and icon dictionary stop the
contract; a missing brandbook, editing guide, intro, outro, b-roll or prop
folder is listed as a warning and read once it is added.

**Configured font/logo is missing.** Assets resolve relative to the target
project, never the installed skill. Install the font inside WSL or set
`font_file`; fix `logo_file` when `logo_usage: required`. Ubuntu bootstrap
installs Lato and Noto Sans. `doctor`, run inside the project, checks the brand
font by name and prints the command, e.g. `sudo apt install fonts-lato`; in a
fresh cloud session install it before the first render.

**Face detection cannot download its model.** `motion qa` and face or speaker
reframing need YuNet (`face_detection_yunet_2023mar.onnx`, about 233 KB),
fetched from GitHub on first use. Behind a proxy that answers HTTP 403, or
offline, download it another way and point
`SOCIAL_VIDEO_YUNET_MODEL=/path/to/face_detection_yunet_2023mar.onnx` at it, or
copy it to the models folder the error names. Nothing is downloaded when the
variable is set. Without the model, `motion qa` reports faces as not measured
and `--reframe center` still works.

**`config validate` and the `edit/` folder.** Without `--workspace` it only
validates; it never creates a workspace in the project root.

**Stage 5 output stayed temporary.** Use `social-video-agent deliver edit
--output /durable/path --with-captions`. `/tmp` is rejected. Alternatively set
an approved `delivery_output` in project config.

**No ffmpeg.** Install via the system package manager, or
`social-video-agent doctor --install-ffmpeg` to fetch a static build with no
administrator rights.

**Remotion or its browser is missing.** Keep the repository in the WSL Linux
filesystem, then rerun `./scripts/wsl/bootstrap.sh`. The bootstrap runs
`npm ci` from the lockfile and `npx remotion browser ensure`; do not put
`node_modules` under `/mnt/c`.

**Stage 0 asks about a Remotion license.** This is intentional and happens
before project/media discovery. Select `free_license_eligible` only if you have
confirmed you meet the current free-license terms, or
`company_license_confirmed` after obtaining the appropriate license. If neither
applies, the normal workflow stops. An explicit `--renderer ffmpeg` opt-out is
available for the core non-Remotion renderer.

**Stage 0 asks again in a new session.** Record the declaration for the project
instead of for one edit: `social-video-agent remotion-license attest
DECLARATION --project-root PROJECT --accept-terms`. `remotion-license status`
shows what is stored and whether it is usable. The CLI asks again on purpose
after a revocation, a change of terms URL, a new release line, or a year;
`remotion-license refresh --accept-terms` re-confirms the same statement. A
`--remotion-license` flag always wins for that one edit.

**A workspace says it was created with another version.** A patch release
resumes a workspace; another release line (2.10 to 2.11) does not. Start a new
one with `workflow init`, copying a hand-corrected `transcripts/<id>.json`
across first, or install the older release to finish the edit. See
`docs/migrations/2.x-defaults-and-workspaces.md` in the repository.

**The render stops: this ffmpeg has no libass.** It cannot burn captions in,
and no longer renders without them. Run `social-video-agent doctor
--install-ffmpeg`, or install an ffmpeg built with libass.

**A `picture` note says a recording will be enlarged, or is heavily
compressed.** The file is small or was sent through a messenger. The edit
continues and the render sharpens and lightly denoises it, but no filter
restores the detail: ask the person who recorded it for the original file,
then `sources add` it under the same id. See `picture.md`.

**The picture looks different after an update.** `picture_policy: measured`
is the default from 2.12: a dark recording is lifted, an enlarged one
sharpened. The render prints what it changed; `--no-picture-correction` or
`picture_policy: none` renders the picture as recorded.

**A Remotion render looks stuck.** Without a terminal it logs a line at each
quarter; with one it shows a bar. It is stopped after four hours with the last
lines Chrome printed. If a render is wrong only after the compositions were
edited by hand, set `SOCIAL_VIDEO_REMOTION_BUNDLE_CACHE=off` once to rule the
kept compositor out; it is rebuilt on its own whenever its sources change.

**Remotion says `motion-plan.json` is missing.** Stage 2 has not completed its
visual plan. Create the validated artifact described in `artifacts.md`; do not
replace it with ad-hoc React edits or random effects.

**Captions do not appear.** The ffmpeg build lacks libass. `doctor` reports
this. Homebrew's formula has shipped without it.

**Part of the edit has no captions.** Captions come from the transcript whose
`source_id` is the recording the range plays. `compile` warns when the edit
hears a recording no transcript covers ("no transcript of 'odpowiedz'...") and
names the transcripts it has; a file under `transcripts/` that holds another
recording's id is refused. Transcribe that recording into the workspace, or
fix the `source_id` if it is the same recording under another name.

**Captions render as empty boxes.** The font lacks those glyphs. `doctor`
reports coverage per language. Install Noto Sans.

**HDR footage looks washed out or fails.** Tone mapping needs ffmpeg built with
libzimg. `doctor` reports it; SDR sources are unaffected.

**Transcription is slow.** It runs on CPU by default. A visible CUDA device is
not necessarily a usable one — CTranslate2 needs a matching cuBLAS and cuDNN,
and transcription falls back to CPU automatically when they are missing.
`SOCIAL_VIDEO_FORCE_CPU=1` skips the attempt. Smaller models are much faster;
`base` is often enough for cutting.

**Captions drift or say things nobody said.** `transcribe` warns when the
transcript is unfit to cut on and names a model to retry with. Speech over
music needs `medium` rather than `small`; a looping phrase is a decoding
hallucination; an `.en` model translates other languages into English instead
of transcribing them. When even `large-v3` struggles, try a cleaner track.

**The wrong audio is transcribed.** Multi-track recordings are common — OBS puts
desktop audio on track 0 and the microphone on track 1. `inspect` lists the
tracks; use `--audio-track 1`. A silent track is refused with an explanation
rather than transcribed.

**Phone video is sideways.** Rotation metadata is read from the display matrix
and applied. `inspect` shows stored size, display size, and rotation separately.

**Cuts sound abrupt.** Cut boundaries snap to word edges and carry short fades.
If it still feels tight, raise `cut_padding` in the profile.

**The last syllable is cut, or the reel opens on silence.** Whisper's word
edges are not where the sound is. `compile` moves range edges to the heard
speech by default and prints each move; check that it ran with
`--acoustic-edges` (the default) and read its warnings -- "speech carries on
... after the edit ends" means the plan's out-point is still inside a word.
Edges stay on the words when a recording is missing from the source manifest
(`sources add`).

**A word spans a pause, or words are seconds off.** `transcribe` lists
`suspect_words` with a `--refine START-END` span for each passage; re-run just
those with `--model large-v3`. Do not copy fragments in by hand.

**A transcript correction did not reach the edit.** `transcripts/<id>.json` is
read first for every recording; the cache only fills it. If it still seems
ignored, the file no longer matches the recording (`workspace_transcript`
logs "made from a different version"): transcribe again.

**"has no audio track, so it cannot be transcribed" in `compile`.** The source
argument is a picture whose sound comes from elsewhere. Leave it out
(`compile -w WORKSPACE`) or keep it: a picture-only source is accepted when the
plan's sound is transcribed.

**A new file for an existing edit.** `sources add FILE -w WORKSPACE --id ID`;
never re-run `workflow init` for it.

**A zoom or speed fix vanished after `compile --force`.** Put it on the plan
item (`zoom`, `speed`, `grade`); `compile` lists the `qa-editorial.json` fixes
it dropped.

**Lips and sound look out of sync on a cut.** A transition over a mouth that is
still talking blurs it for ~0.4 s. Use the `jump` `motion suggest` proposes
(a sharp 1.1 framing change) instead; `motion qa` names such transitions.

**`audio/video sync against base` fails.** The composited file's sound moved
against its picture. Since 2.4 the Remotion route copies the base audio
unchanged, so this means a stale render or a hand-edited file: re-render. Do
not shift the audio by a fixed amount to compensate.

**The end card's link breaks, or the card vanishes on the last frame.** Both
were fixed in 2.4: the text is measured with links kept whole, and an element
that reaches the last frame stays on it. A text that cannot fit at a readable
size is refused with the piece that would not.

**"label ... does not fit the scene frame's title tab".** Shorten the title to
the length the message names; the limit is the frame's width (about 40
characters at 1080 px, fewer in wide letters). `motion labels` refuses such a
title before writing it, `compile` and `motion qa` name it, and the render
stops on it, so it is found before a render is started.

**"delivered file hash mismatch".** A delivered file is no longer the file
the manifest recorded; the message gives its size then and now and when it was
last written. Every copy into the destination is written beside its final name
and read back before its hash is recorded, so a destination that does not keep
what is written (a Windows drive under WSL, a synced or network folder, a file
open in a player) stops the delivery at once, naming the file. Close the file,
or deliver to another folder, and deliver again.

**The delivered file is too large for the bridge.** `deliver --max-size-mb 30`
re-encodes only the picture to fit and keeps the audio stream as it was.

**VLC has no sound, Windows playback stutters, or audio bitrate is absurd.**
Re-render with the current CLI and run `social-video-agent qa WORKSPACE`. QA now
blocks nonstandard VFR output, compressed/non-monotonic AAC timestamps, wrong
AAC cadence, stream-duration mismatch, and incomplete decoding. Do not repair
the file with an external post-trim.

**The ending looks frozen.** Audio outlasts the safe moving image and the EDL
lacks a suitable visual ending. Choose a second approved B-roll shot, adjust
its timing, use an approved return shot, trim only at an edit-plan-approved
sentence boundary, or provide a designed end card. A sub-0.75-second hold may
be declared explicitly. Longer holds need supervising-editor approval and a
reason; automatic zooms, loops, and synthetic motion are not fixes.

**The edit feels over-cut.** Use a more restrained profile (`calm-expert`), or
raise `max_pause` and `min_pause`. The mechanical pass only removes dead air,
isolated filler, and repeated phrases — everything else was your decision.

## Platform notes

- **Windows + Codex**: select WSL2 as the agent environment. The CLI accepts
  pasted drive-letter paths and converts them with `wslpath`; it never invokes
  Windows-side Python or `ffmpeg.exe`.
- **WSL2**: keep the repository and intermediates under `~`. Media may stay on
  `/mnt/c`; the default workspace then moves high-I/O work into the Linux cache.
- **macOS**: check the ffmpeg build includes libass.

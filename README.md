# social-video-agent

**An agent-native, local-first editor that turns existing recordings into Reels,
Shorts and TikToks.**

A coding agent (Codex or Claude) makes the editorial decisions from an
inspectable transcript. FFmpeg cuts frame-accurately, Remotion adds a designed
motion layer, and every step leaves an artifact you can read, change and resume
from. Sources are never modified, media stays on your machine, and no paid AI
API key is required.

```text
recording → local transcript → edit plan → EDL + motion plan → FFmpeg base → Remotion → QA → delivery
```

**Contents:** [What it can do](#what-it-can-do) ·
[Quick start](#quick-start) · [Installation](#installation) ·
[How it works](#how-it-works) · [Motion design](#motion-design) ·
[CLI](#cli) · [Development](#development-and-releases) ·
[Privacy and licences](#privacy-and-licences) ·
[Known limitations](#known-limitations)

## What it can do

**Edit from the transcript**
- Local transcription with faster-whisper (Polish, English and every other
  Whisper language) with word timings and content-addressed caching; optional
  WhisperX word alignment and pyannote speaker diarization. A transcript
  unfit to cut on — music under the voice, decoding loops, an English-only
  model on Polish — is reported with the model to retry with.
- An editorial plan the agent writes and you review, compiled into a
  word-aligned EDL. Nothing is cut that the plan does not say. One plan may
  cut between several recordings and put a voice recorded on its own under
  another shot; captions come from all of them as one track, and a misheard
  word is fixed with `captions fix`.
- Cut candidates found from timing — hesitations (`yyy`, `eee`, `um`), doubled
  words, restarted phrases, long pauses — applied only when the agent accepts
  them.
- Content first: frame 0 is the scene and the first caption carries the whole
  first sentence from 0.0 s; the cover is a separate `cover.jpg`, never in the
  timeline; a montage brief drives the first caption, labels and cover, and
  delivery refuses an opening that breaks the rule.
- `reel-check`: the short-form practices that measure (hook within a second,
  length window per platform, dead air, holds, captions, payoff, an honest ask
  for a save or a send), advisory and recorded at delivery.
- One long recording into several standalone shorts, or a folder of recordings
  as one batch under a shared brand.
- Captions translated by the agent into other languages, checked against the
  caption limits and delivered as their own variants. No dubbing.

**Motion that holds a viewer**
- One `motion_energy` setting — `calm`, `lively`, `bold` — sets punch-ins,
  transitions, accent density and caption animation together.
- Accent candidates found in what is said: counting figures, numbered steps,
  callouts for questions, push-ins on punchlines and turns, transitions on
  jumping cuts — snapped to the beat of the music bed. A full-frame hook card
  from the first line is proposed only under `opening_policy: free`.
- Brand-driven graphics in three style packs, from lower thirds and stats to
  charts, before/after comparisons and logo reveals.
- Graphics on the spoken word: list points that enter as they are said, a
  habit crossed out and replaced, speech and message bubbles, licensed icons
  over the head, a process bar, a word built letter by letter, an image card
  over the speaker, and, when nothing else fits, a checked Remotion component
  written for one sentence.
- Scene labels that never look like captions: a chip in the top zone, or the
  title of a frame around the scene's captions that flips when the next scene
  takes over -- the same layout on both renderers.
- Sound under the motion from your own library, b-roll from your own clips,
  hook A/B variants and a review sheet of every animated moment.
- "Make it feel like this one": a reference video's shot length, cut rate,
  pauses and hook timing measured and mapped onto the energy level. Only the
  rhythm is borrowed.
- On a Claude host with Motion, hook, chapter and end cards designed as a
  Claude Motion film you export, imported and checked against the brand.

**Captions that match the brand**
- Laid out against the real font's metrics and never truncated.
- Active-word highlight with `pop` or `box` animation, brand-keyword emphasis,
  per-speaker colours and rounded boxes — drawn by both renderers.
- Glyph preflight, so `Zażółć gęślą jaźń` renders instead of empty boxes.

**Framing for 9:16**
- Face-aware reframing with smoothing and scene-cut snapping; speaker framing
  that follows diarized turns and cuts between faces.
- Split layouts: two speakers stacked, or a screen share above the presenter.
- Passages of one recording that follow each other run on without a cut; a
  short jump mid-speech gets a proposed change of framing instead of a blur.
- The speaker's eyes on the upper third; a zoom pushes in on the face, and QA
  says when two ranges frame a speaker differently.

**Picture**
- Measured picture correction: a dark recording lifted toward the well-lit
  ones of the same edit, an enlarged one sharpened, a heavily compressed one
  lightly denoised — each with a ceiling, none on a good recording, every
  change reported.
- A recording too small or too compressed to fill the frame is named when it
  is added, so the original can be asked for.

**Audio**
- Measured voice cleanup: only the repairs a recording needs, each with a
  ceiling, every change reported.
- Every recording's speech at one level, so two speakers are not two volumes.
- Loudness normalisation with one gain rather than a level ridden over time,
  music beds with ducking, and sound effects.

**Checks before anything ships**
- Technical QA of every render against its EDL, brand QA against an executable
  brand contract, and per-platform safe zones for Reels, Shorts and TikTok.

**Delivery and handoff**
- Immutable delivery variants with a verified manifest, SRT/VTT or burned-in
  captions, covers and validated publishing metadata.
- Four cover layouts (bottom, top, boxed, big number), compared side by side
  and kept inside the crop a profile grid shows.
- The cut exported to Premiere, Final Cut, DaVinci Resolve (FCPXML),
  OpenTimelineIO and CMX 3600, frame for frame with the render.

**A workflow an agent can resume**
- Six persistent stages, each gated on the artifacts the next one needs, with a
  recommended model per stage and a ready-to-send continuation prompt.
- Linux, macOS and Windows 11 through WSL2, including a native Windows agent
  driving the engine in WSL2.

## Quick start

A complete pass by hand, on the FFmpeg route so it needs neither a licence
declaration nor a motion plan:

```bash
social-video-agent doctor
social-video-agent workflow init interview.mp4 --project-root . --renderer ffmpeg
social-video-agent plan interview.mp4 -w edit --goal '45 second Reel'
social-video-agent cuts find interview.mp4 -w edit        # review the candidates
social-video-agent cuts accept -w edit --kind pause --confidence high
social-video-agent compile interview.mp4 -w edit --force
social-video-agent render edit --quality preview
social-video-agent qa edit --platform reels
social-video-agent export edit                            # hand the cut to an NLE
```

In normal use you simply ask the agent — *“Edit this video into a vertical
Reel”* — and the skill runs these steps, adds the Remotion motion layer after
the Stage 0 licence declaration, and stops at each stage boundary.

## Installation

### Windows 11 with Codex in WSL2 (recommended)

ChatGPT Desktop runs on Windows while Codex and every media tool run inside
WSL2. Do not install a second copy of Python, FFmpeg or Node on Windows.

1. Install WSL2 from an Administrator PowerShell, then restart if asked:

   ```powershell
   wsl --install
   ```

2. In ChatGPT Desktop open **Settings → Agent environment**, choose **Windows
   Subsystem for Linux**, pick the distribution and restart the app.

3. In WSL, clone into the Linux filesystem and bootstrap:

   ```bash
   mkdir -p ~/projects && cd ~/projects
   git clone https://github.com/bartlomiejborzucki/social-video-agent.git
   cd social-video-agent
   ./scripts/wsl/bootstrap.sh
   social-video-agent doctor
   ```

4. Open `~/projects/social-video-agent` in Codex and ask for an edit.

Keep the repository in the WSL filesystem, not under `/mnt/c`: Git, Python
environments, `node_modules`, frame extraction and render caches are much slower
across the mounted Windows drive. Your media may stay on Windows — see
[Windows media paths](#windows-media-paths).

### Native Windows agent, engine in WSL2 (hybrid)

When the agent itself runs natively on Windows, it keeps its own tools —
ImageGen, Canva MCP, Windows Chrome — and delegates every media operation to the
engine in WSL2 through one bridge,
[`scripts/windows/social-video-agent.ps1`](scripts/windows/social-video-agent.ps1).

Install from inside WSL:

```bash
./scripts/wsl/bootstrap.sh              # the engine, in WSL only
python3 scripts/install_skills.py       # copies the skill to Windows .agents\skills
```

Then, from PowerShell:

```powershell
.\scripts\windows\social-video-agent.ps1 doctor
.\scripts\windows\social-video-agent.ps1 -Distribution Ubuntu-24.04 doctor
```

The adapter passes arguments as an array, starts the engine with
`wsl.exe --exec` by its absolute path, never uses `Invoke-Expression` or
`sh -lc`, tells the engine the agent is on Windows (so `runtime.json` records
`windows-agent-wsl-runtime`), passes stdout, stderr and the exit code through,
and refuses to fall back to `ffmpeg.exe`, Windows Python or Windows Node. With
several WSL 2 distributions and no default it stops rather than choosing one.

`runtime_mode: auto` detects the mode from the real platform of the agent
process — never from a terminal preference. Pin it with `runtime_mode:` or
`SOCIAL_VIDEO_RUNTIME_MODE`, and name a distribution with `wsl_distribution:` or
`SOCIAL_VIDEO_WSL_DISTRIBUTION`.

**Updating a 1.0.0 hybrid installation:** pull inside WSL, rerun
`./scripts/wsl/bootstrap.sh` and `python3 scripts/install_skills.py` (it
replaces the old Linux symlink on the Windows side with a real copy), and start
a new Codex session. A manual `/usr/local/bin/social-video-agent` link is no
longer needed.

### Linux and macOS

Install Python 3.10–3.13, `uv`, FFmpeg with libass, fontconfig, a font with the
glyphs you need, Node.js 20+ and npm, then:

```bash
uv sync --extra dev
npm ci
npx remotion browser ensure
uv run social-video-agent doctor
```

The WSL bootstrap targets Ubuntu/Debian; other distributions get the exact
prerequisite list instead. On macOS check that your FFmpeg has the `subtitles`
filter.

### From a release wheel

A wheel from a GitHub release carries the compositor sources but not Remotion
itself. Install Remotion's locked packages and headless browser once:

```bash
social-video-agent doctor --install-remotion
```

### Codex and Claude plugin

The one canonical skill is
[`skills/social-video-agent/SKILL.md`](skills/social-video-agent/SKILL.md).

```bash
codex plugin marketplace add bartlomiejborzucki/social-video-agent
codex plugin add social-video-agent@social-video-agent
```

See [plugin installation](docs/plugin-installation.md). The plugin carries
workflow knowledge only — no FFmpeg, virtual environment, `node_modules` or
model weights. `./scripts/build-skill.sh` builds a lightweight
`dist/social-video-agent-skill.zip`.

In Claude Code the plugin also adds a `SessionStart` hook
([`hooks/hooks.json`](hooks/hooks.json)). When a session opens in a video
project it tells the agent which edits are in progress and at which stage
(`social-video-agent workflow brief`); anywhere else it prints nothing. The
hook runs bash, so it applies on Linux, macOS and inside WSL2.

### Checking the setup

`social-video-agent doctor` checks the runtime mode, FFmpeg and libass, Python
dependencies, local transcription, fonts, Node, the locked Remotion packages,
Chrome Headless Shell, plugin files and the workspace, and says what to do about
every failure. GPU/CUDA is optional; models download only when transcription
first needs one.

## How it works

### Staged workflow

State lives in `edit/workflow-state.json`, so changing model or starting a new
conversation loses nothing. Each stage is gated on the artifacts the next one
needs:

| Stage | Work | Model tier (balanced budget) |
|---|---|---|
| 0/1 | discovery, licence declaration, editorial plan | editorial, strong |
| 2 | EDL, captions, motion plan, preview, technical QA | execution, balanced |
| 3 | supervising-editor review | editorial, strong |
| 4 | approved fixes, final render, brand QA | execution, balanced |
| 5 | delivery variants | mechanical, fast |

At each boundary the agent saves state, stops, names the recommended model and
gives a short continuation prompt; it never claims to switch models itself. Ask
*“Where are we?”* to resume. `--workflow-mode continuous` runs every stage
without stops, with every artifact and check still in place. Budgets are
`economical`, `balanced` and `quality`; the escalation tier is never chosen
automatically. Which OpenAI and Claude model a tier means today is one file,
[`model-routing.json`](src/social_video/workflow/model-routing.json);
`workflow status` prints the names for the current stage.

```bash
social-video-agent workflow init interview.mp4 --project-root . --language pl
social-video-agent workflow status edit --language pl
social-video-agent workflow complete 1 --workspace edit --language pl
```

Stage 3 can end in a person's approval rather than the agent's:
`deliver edit --review-copy -o DIR` writes a `NAME-REVIEW` set to watch (with
and without music, SRT, `--max-size-mb`), and `workflow approve -w edit --by
NAME --note "..."` records who approved it, when, and which file they watched.

### Project context and the brand contract

The agent starts from the project, not from generic defaults. A bounded
discovery pass reads `social-video.yaml`, `AGENTS.md`, brandbooks, video and
tone-of-voice guides, fonts, logos and templates — skipping `.git`,
dependencies, builds, caches and renders — and records every claim with its
source in `edit/context/`. Explicit user instructions always win.

`social-video-agent config init .` writes `.social-video/config.yaml`;
`config validate` compiles it into an executable `brand-contract.json` that
every render and brand QA are held to. Specify only what the project needs:

```yaml
schema_version: 1
brand_name: Example
font: Lato
font_file: assets/fonts/Lato-Bold.ttf
brand_colors: ["#28BCA5"]
caption_style:
  background_color: "#28BCA5"
  background_style: rounded_box
  active_word_highlight: true
  animation: pop
  emphasis_words: [Studio, 5G]
motion_energy: lively
style_pack: editorial
music_policy: none
sfx_policy: optional
audio_cleanup_policy: measured
picture_policy: measured
default_resolution: "1080x1920"
delivery_output: exports/social
```

A config from before 0.4 stays valid discovery context; `config migrate` lists
each value that needs a human decision and never guesses an editorial one.

### Captions

Captions are laid out in Python against the project font's own metrics and
handed to the renderer as explicit lines, so nothing is wrapped, clamped or
ellipsised later. A cue that does not fit is wrapped, then shrunk (to at most
72% of its size), then refused with its text named — never truncated.

| Key | Reference | Why |
|---|---|---|
| `font_size_pct` | `3.6` | ~69 px at 1080×1920; an ordinary Polish phrase fits two lines |
| `max_words_per_cue` / `max_chars_per_cue` | `4` / `24` | the sentence breaks on words before the frame edge |
| `bottom_margin_pct` | `22` | clears the platform UI |
| `outline_or_shadow` | `none` | an outline on a box costs line width |
| `emphasis_mark` | `none` | `highlight`, `underline` or `circle` on emphasis words (Remotion only) |
| `background_style` | `rounded_box` | `rounded_lines` gives each line its own joined box (Remotion only) |
| `upcoming_word_opacity` | `1.0` | below 1, the words not spoken yet are dimmed (Remotion only) |

Brand QA checks what was drawn: lost text, an added ellipsis, a line wider than
the box, a missing highlight, emphasis or animation.

### Voice cleanup

`audio_cleanup_policy: measured` measures the recording first — noise floor,
rumble, mains hum, sibilance, loudness range, clipping — and applies only what
crosses its threshold, each repair capped:

| Measured | Applied | Ceiling |
|---|---|---|
| energy below 60 Hz within 15 dB of the voice | high-pass at 80 Hz | two poles |
| a narrow mains tone within 18 dB of the voice | notch at the fundamental | −15 dB |
| SNR under 20 dB over an audible floor | `afftdn` | 10 dB |
| 5–9 kHz within 8 dB of the voice | de-esser | 0.15 |
| loudness range over 12 LU | compressor | 2:1 |
| peaks at or above −0.1 dBFS | nothing | reported, never repaired |

A clean recording comes out untouched. Every render lists what it changed and
how to undo it (`--no-audio-cleanup` or `audio_cleanup_policy: none`).

Under the same policy the speech of each recording in an edit is measured on
its own and moved toward the level they share (6 dB at most), so a question
and an answer recorded on two phones play at one volume. The mix is then
normalised with a single gain; where that gain does not fit under the
true-peak ceiling a limiter catches the peaks, instead of the level being
ridden over time.

### Picture correction

`picture_policy: measured` does for the picture what the voice cleanup does
for the sound. Each recording is measured where the edit shows it, and only
what crosses a threshold is corrected, inside a ceiling:

| Measured | Applied | Ceiling |
|---|---|---|
| median brightness under 105 of 255 | lift toward the well-lit recordings of the edit | gamma 1.35 |
| a lift, or a flat picture | contrast | 1.10 |
| enlarged 1.15× or more | sharpening after the scale | 0.8 |
| under 0.05 bits per pixel | light denoise | fixed |
| a colour cast | nothing | reported, never corrected |

A good recording comes out untouched, and a well-lit one is never darkened to
match. No filter restores what a small file does not hold, so `inspect`,
`sources add`, `workflow init` and QA name a recording that will be enlarged
1.5× or more, or is heavily compressed, while the original can still be asked
for. Undo with `--no-picture-correction` or `picture_policy: none`.

### Remotion and its licence

Remotion is the default compositor. It uses a source-available licence, so
Stage 0 stops until the user records `free_license_eligible` or
`company_license_confirmed` after reading the
[current terms](https://www.remotion.dev/license). Declare once per project:

```bash
social-video-agent remotion-license attest free_license_eligible --project-root . --accept-terms
social-video-agent remotion-license status --project-root .
```

The declaration is stored beside the config, asked again after a revocation, a
new release line or a year, and never derived from company data. Projects that
cannot use Remotion render with `--renderer ffmpeg`, which still draws rounded
caption boxes, highlights and emphasis; `workflow renderer remotion` switches an
existing workspace later.

A Remotion render shows its progress on a terminal (and logs a line per
quarter without one), and stops with an error after four hours instead of
waiting on a browser that never answers. The built compositor is kept between
renders under the cache directory and rebuilt when the compositions, the
lockfile or a reel's custom components change; that saves the few seconds of
bundling per render and one copy of the base video. Set
`SOCIAL_VIDEO_REMOTION_BUNDLE_CACHE=off` to build one per render.

### Windows media paths

Media may live on Windows drives. Inside WSL both forms are accepted, and a
pasted drive-letter path is converted once with `wslpath`:

```text
C:\Users\User\Videos\Mój film.mp4   ↔   /mnt/c/Users/User/Videos/Mój film.mp4
```

For a source under `/mnt/<drive>`, heavy intermediates stay in
`~/.cache/social-video-agent` and only the final file is copied back. Override
the cache root with `SOCIAL_VIDEO_HOME`.

### Images and plates

Cover and end-card backgrounds may come from the user's own material, a real
frame, Canva, the agent's own image tool, or the OpenAI/Gemini APIs with the
user's key — in that order of preference, with consent, and blocked entirely by
`image_generation_policy: none`. Every word on screen is drawn locally; image
tools only draw backgrounds. See
[generated visuals](skills/social-video-agent/references/generated-visuals.md).

### Delivery and handoff

Rendering finishes and fully decodes a private file first, then publishes it
atomically — a partial MP4 never appears under its final name. The delivery
contract is H.264 `yuv420p` BT.709, constant frame rate, AAC-LC stereo 48 kHz,
`faststart`, 720×1280 preview and 1080×1920 final.

```bash
social-video-agent deliver edit --output ./delivery --with-captions --srt --vtt --poster --publish
social-video-agent export edit --format fcpxml
```

Every delivered video is named `NAME-FINAL.mp4` — the name asked for with
`--name`, else the edit's, else the recording's — with its variant after it
(`-no-captions`, `-en`, `-1080x1350`). An edit with a music bed is delivered
twice, as approved and as `NAME-FINAL-no-music.mp4` (written by the same
render, `final/final-no-music.mp4`), because a bed mixed into
the file and a sound added in an app would play together: the notes printed
with the delivery say to post the one without music on Instagram Reels and add
a sound there under the voice, the one with music on TikTok and YouTube
Shorts, and that the apps' popular music is not licensed for ads, paid
partnerships and business accounts. The tool never sources or clears music.

`delivery-manifest.json` records every file with its hash and the identical EDL
hash from before and after delivery. `export` writes FCPXML, Premiere/FCP7 XML,
OpenTimelineIO and CMX 3600, and lists what a timeline cannot carry.

## Motion design

A well-cut short that never moves reads as a recording. The skill gives every
cut a rhythm — something changes every 3–5 seconds — sized to the project's
energy level:

| `motion_energy` | Punch-in up to | Transitions | Accents | Spoken word |
|---|---|---|---|---|
| `calm` | 1.12 | none | ~4/min | highlight |
| `lively` | 1.18 | ~4/min | ~10/min | `pop` |
| `bold` | 1.25 | ~8/min | ~16/min | `box` |

**Accents from what is said.** `motion suggest` finds figures (a counting
stat), enumerations (numbered steps), questions (a callout), punchlines and
turns (“ale”, “instead”: a push-in) and jumping cuts (a transition). The first
line becomes a full-frame hook card only under `opening_policy: free`; content
first, the default, keeps frame 0 on the scene. Each candidate has an id and a
confidence, spaced to the energy level and snapped to the beats of the music
bed.
Nothing changes until the agent accepts it:

```bash
social-video-agent motion suggest interview.mp4 -w edit
social-video-agent motion accept -w edit acc-001 acc-003 --kind transition
```

**Graphics.** Each has a timeline interval and a reason: `hook_card`, `hook`,
`lower_third`, `callout`, `quote`, `stat`, `chart`, `compare`, `list`, `steps`,
`chapter`, `cta`, `progress`, `logo_reveal` and `end_card`. `style_pack` —
`editorial`, `bold-social` or `tech-minimal` — sets their look in the brand's
colours and font. Graphics on the spoken word — `strike`, `bubble`, `icon`,
`process`, `kinetic_word`, `inset` and `custom` — are anchored to caption words
and sit over the speaker's head; list points can enter on their words too.
Over the speaker without covering the scene: `label`, `sticker`, `hook_title`,
`end_teaser`, `insert` and `prop`. The whole vocabulary is the
`MotionElementType` enum in `schemas/motion.py`, which a test holds equal to
the compositor's types. Transitions (`zoom`, `slide`, `flash`, `light_leak`)
sit on cuts; punch-ins move the picture while captions and graphics stay put.

A plan's times are on the output timeline; `at_word` puts a graphic on a
spoken word and `at_source: {source, time}` on a moment of a recording, so
neither has to be worked out by hand or redone after a recompile. `motion
labels` writes a label per scene from the `beat` of the edit's ranges. A card
over the head is drawn smaller when it would reach the speaker's forehead.
An `end_card` with `layout: profiles` names the people in the reel — round
portraits, names, handles — with what comes next and a closing line.

**Sound, b-roll and review.**

```bash
social-video-agent motion sfx ./sfx -w edit                 # whoosh, pop, hit from a folder
social-video-agent motion sfx -w edit                       # or the built-in CC0 set
social-video-agent broll suggest interview.mp4 --library ./b-roll -w edit
social-video-agent broll accept -w edit br-001
social-video-agent motion variants -w edit --text "Hook A" --text "Hook B"
social-video-agent motion qa -w edit                        # qa/qa-motion.json, measured
social-video-agent motion sheet -w edit                     # qa/motion-sheet.png, coloured by it
```

**Matching a reference.** `style analyze` measures a video the user wants the
edit to feel like — shot lengths, cut rate, pauses, speaking pace and when the
first sentence lands — and maps them onto `motion_energy`, a target shot
length and a hook deadline. A contact sheet of one frame per shot lets the
agent pick the closest style pack. Only numbers are kept, and project config
is not changed:

```bash
social-video-agent style analyze reference.mp4 -w edit --transcribe
```

**Claude Motion segments.** On a Claude host with the Motion artifact type,
a full-frame graphic can be designed as a Motion film. The CLI writes the
spec, the agent writes the film, you export it, and the CLI imports it in place
of the graphic. The recording never leaves the machine:

```bash
social-video-agent motion film spec -w edit --claude-motion available
social-video-agent motion film import film.mp4 -w edit --film-id main-film --font-used "Lato"
```

B-roll is matched by file name and tags, tolerant of Polish inflection
(“samochodu” finds `samochod.mp4`). Sound and music are local files; no licence
declaration is required. The render refuses any movement above the energy
level's limits.

## CLI

The command is `social-video-agent` (`social-video` is an alias). Every command
that reports information supports `--json`.

| Area | Commands |
|---|---|
| Setup | `doctor`, `version`, `profiles`, `config init/validate/migrate`, `remotion-license`, `context inspect/refresh` |
| Workflow | `workflow init/batch/status/resume/complete/renderer/brief` |
| Source | `inspect`, `fetch URL --rights "..."`, `sources add/list/takes`, `transcribe [--diarize]`, `pack` |
| Editing | `plan`, `brief story/import/show`, `cuts find/accept`, `compile`, `shorts list/create`, `apply-editorial-qa` |
| Motion | `motion suggest/accept/labels/sfx/variants/sheet/qa`, `motion film spec/import/remove/status`, `motion custom init/check`, `broll suggest/accept`, `audio bed`, `style analyze/check-analysis` |
| Render and check | `render`, `edit`, `qa`, `hook check`, `opening-qa`, `reel-check`, `platforms` |
| Images | `image status/prompt/register/capabilities/plate`, `cover` |
| Output | `deliver`, `export`, `captions translate/apply/fix` |
| Agents | `mcp serve`, `mcp tools` |

Run `social-video-agent COMMAND --help` for options.

### MCP server

`social-video-agent mcp serve` offers the commands as MCP tools over stdio, for
any agent that speaks MCP. Each tool runs the matching command with `--json`,
so the gates and QA are the CLI's own. Declaring the Remotion licence, every
consent and installing software stay commands the user runs; a test keeps the
tools level with the CLI, so a new command or option is either offered or
listed with the reason it is not (`social-video-agent mcp tools`).

```bash
pip install 'social-video-agent[mcp]'
claude mcp add social-video-agent -- social-video-agent mcp serve
```

For Codex, add it to `~/.codex/config.toml`:

```toml
[mcp_servers.social-video-agent]
command = "social-video-agent"
args = ["mcp", "serve"]
```

## Development and releases

```bash
uv sync --extra dev
uv run pytest                 # everything; `-m remotion` selects the compositor tests
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run python scripts/validate_distribution.py
./scripts/release-check.sh
```

Media fixtures are generated deterministically with FFmpeg. CI runs Python
3.10–3.13, FFmpeg 6 and 7, unit tests on Windows and macOS, PowerShell
adapter tests against a stand-in `wsl.exe`, real Remotion renders, wheel
installation and NLE exports read back by OpenTimelineIO. Generic Linux CI is
not a real Windows machine: the [Windows 11 acceptance
checklist](docs/testing/windows-wsl2-acceptance.md) is a manual release gate.
Releasing and PyPI trusted publishing are described in
[CONTRIBUTING.md](CONTRIBUTING.md).

## Privacy and licences

Media processing is local. Models are downloaded once on first use and never
committed. Nothing leaves the machine unless the user asks for it — an image
prompt to a cloud tool, a URL download — and says so.

Finished renders append their timings to a local `render-log.jsonl` in the app
home (sizes, durations and seconds only; no paths or text), which is how
`render` estimates the next one. `SOCIAL_VIDEO_RENDER_LOG` moves the file and
`SOCIAL_VIDEO_RENDER_LOG=off` turns it off.

The project is Apache-2.0 and includes attributed MIT-licensed work from
[browser-use/video-use](https://github.com/browser-use/video-use). See
[UPSTREAM.md](UPSTREAM.md), [NOTICE](NOTICE) and
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Known limitations

- Clip selection for multi-short workflows and every accepted cut, accent and
  b-roll clip stay editorial decisions: the code proposes, the agent decides.
- Platform safe zones are conservative estimates of the feed UI, not published
  specifications; check on a real device before a campaign.
- Motion QA places graphics from a table that mirrors the Remotion layout and
  measures faces only where the YuNet model is already available.
- Music and effects are never sourced or licence-cleared by this tool.
- Speaker framing uses audio-correlated mouth motion and diarized turns, not
  neural active-speaker detection (`LR-ASD` is the recorded next step).
- WhisperX and pyannote are opt-in and not exercised in CI, which never
  installs PyTorch; diarization needs your own Hugging Face token.
- The graphics vocabulary is fixed; the tool does not invent bespoke
  illustration or 3D work.
- Claude Motion segments need a Claude Team or Enterprise session with the
  Motion type, a manual export from the film's page, and are full frame only
  ([ADR-005](docs/architecture/ADR-005-claude-motion-segments.md)).
- Word animation (`pop`, `box`) is drawn by Remotion; the FFmpeg route draws a
  colour highlight instead and brand QA says so.
- Windows 11 `/mnt/c` acceptance is recorded by hand for each release.
- The MCP server speaks stdio only, and has not been tested through the
  Windows adapter.

**Project documents:** [roadmap](docs/ROADMAP.md) ·
[changelog](CHANGELOG.md) · [contributing](CONTRIBUTING.md) ·
[security](SECURITY.md) · [architecture decisions](docs/architecture/) ·
[artifact contract](skills/social-video-agent/references/artifacts.md)

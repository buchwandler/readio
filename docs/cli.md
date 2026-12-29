# CLI reference

Readio's primary workflow surface is centered on `render`, `status`, and `speak`. Specialist CLIs remain available when developers deliberately need direct stage-level control; Readio does not duplicate those stage commands.

```bash
readio --help
readio intent --help
readio render --help
readio status --help
readio speak --help
readio doctor --help
```

## Unified render workflow

A normal render uses a run-scoped temporary workspace. Supply `--bundle PATH` only when the editable SSMD bundle should persist. Passing an existing `.ssmd-bundle` as `SOURCE` also selects persistent mode. Readio never invents a default persistent bundle path or hidden `.readio/` workspace.

```bash
# One-shot render; intermediate workspace is temporary and cleaned afterward.
readio render article.docx --profile narrator.renderprofile.toml --language en-US

# Persistent editable workspace. Initial conversion materializes the full book.
readio render novel.epub --bundle novel.ssmd-bundle \
  --profile narrator.renderprofile.toml --language en-US --chapters 5-17

# Inspect the planned work without executing it.
readio render --config novel.readio.toml --dry-run
readio status novel.ssmd-bundle --profile narrator.renderprofile.toml --chapters 5-17
readio status --config novel.readio.toml
```

`status` and `render --dry-run` use the same read-only workflow inspection. They report workspace mode, selected scope, output, and specialist-backed state/action for each workflow step. Inspection does not create a temporary workspace or mutate artifacts.

`--rebuild-from STAGE` explicitly rebuilds a stage and downstream derived state; choices are `convert`, `compile`, `render-plan`, `render`, `compose`, and `export`. Rebuilding from `convert` while targeting a persistent bundle is explicit consent to reconvert. `--replace-output` separately allows replacing an existing final output; it is not implied by a rebuild. Unknown or unsafe specialist state fails closed rather than triggering broad deletion.

Persistent bundle reuse compares effective conversion settings as well as source identity. Changed preparation settings and legacy bundles with unknown settings are stale and require an explicit rebuild from `convert`. Chapter or document edits remain unsafe to replace, including edits refreshed in bundles that record a generated-content fingerprint. Settings-aware inspection requires an SSMDConvert build with conversion-identity support; older builds fail closed rather than reuse by source identity alone.
The declared SSMDConvert minimum will be raised with the first published version that includes this contract. Until then, an environment resolving an older version fails at the capability check.

Progress and diagnostics go to stderr; `--json` keeps the structured result on stdout. `--no-progress` suppresses progress callbacks only. AudioExport is included in the core installation; `--ffmpeg PATH` and `--ffprobe PATH` select tool executables.

## Render intents

A render intent is reviewable, user-owned TOML. The current schema is `readio.render.v3`; `[input]` describes source content, while workspace mode and persistent bundle path belong under `[workspace]`.

```toml
schema = "readio.render.v3"
kind = "book"

[input]
source = "novel.epub"
chapters = "5-17"
language = "en-US"

[workspace]
mode = "bundle"
bundle = "novel.ssmd-bundle"

[voice]
profile = "narrator.renderprofile.toml"
```

Use `mode = "temporary"` when intermediate state should be discarded after the run. Persistent mode is selected explicitly with a bundle path or by using an existing bundle as the source. On first creation, a persistent book bundle contains the complete source inventory; `input.chapters` scopes downstream planning and rendering, not initial conversion.

```bash
readio profile create --engine kokoro --target v1.0 --voice af_heart \
  --language en-US -o narrator.renderprofile.toml
readio intent document create article.docx \
  --profile narrator.renderprofile.toml --language en-US
readio intent book create novel.epub \
  --profile narrator.renderprofile.toml --language en-US --chapters 5-17 \
  --bundle novel.ssmd-bundle
readio intent show novel.readio.toml --resolved
readio intent validate novel.readio.toml
readio render --config novel.readio.toml --dry-run
readio render --config novel.readio.toml
```

Intent files default to `<source-stem>.readio.toml`; `--output-config`, `--stdout`, `--minimal`, and `--force` control persistence. `intent show --toml` prints normalized TOML; `--resolved` displays config-relative paths and inferred values; `--json` emits structured output. Book intents default to M4B and accept `--chapters`; document intents default to MP3. A VoiceRender RenderProfile remains a separate, user-owned artifact. CLI values override saved intent values.

For a one-off render without saving an intent, provide `SOURCE` and `--profile`. Use `--bundle` to retain the editable workspace; omit it for temporary execution. Existing final outputs require `--replace-output` before replacement.

## Manual specialist workflows

For package-specific stage controls, invoke the specialist CLIs directly. Their APIs own stage schemas, validation, persisted artifacts, and reports. Readio's workflow remains the recommended user-facing file-to-audio path.

## Voice and profile management

These command groups delegate to VoiceRender:

- `engines` and `models` discover, inspect, install, verify, and remove engine models.
- `voices` discovers voices; `voice source` creates and inspects voice-source artifacts; `voice clone` creates a specialist RenderProfile.
- `profile` creates, inspects, validates, refreshes, and manages RenderProfile roles.

Use command-specific help for selectors and options. Install engine backends through VoiceRender extras, for example `python -m pip install "voicerender[kokoro]"`.

### Engine model inventory and lifecycle

Model commands use normalized Readio output for human-readable results:

```bash
readio models list --engine kitten --lang en-US
readio models show kitten-v1 --engine kitten --quality high
readio models install kitten-v1 --engine kitten
readio models verify kitten-v1 --engine kitten
readio models remove kitten-v1 --engine kitten --yes
```

The human inventory columns are `ENGINE`, `TARGET`, `QUALITY`, `STATE`, `LOCAL VERSION`, `AVAILABLE VERSION`, `SIZE`, and `UPDATE`. Missing provider metadata appears as `-` or `unknown`. VoiceRender owns model storage and revision semantics; Readio does not inspect engine caches or install Python distributions.

For compatibility, `--json` without `--normalized-json` retains the existing VoiceRender-native JSON result. Use `--normalized-json` on any model command to request the normalized `readio.engine-models.v1` envelope; the flag implies JSON output. VoiceRender 0.2.12 does not provide authoritative update semantics, so there is no `models update` command and the API reports update as unsupported rather than force-installing.

### Source-aware profiles for SSMD documents

`profile document` inspects explicit voice-role blocks in an existing `.ssmd.md` source using UtterPlan. Inspection does not infer speakers from prose or download language/engine models. Roles appear in source order, with `narrator` first when present; the block counts are useful for reviewing a cast:

```bash
readio profile document inspect SOURCE [--json]
```

Create a complete native VoiceRender RenderProfile in one command:

```text
readio profile document create SOURCE
  --engine ENGINE --target TARGET --language LANGUAGE
  [--voice ROLE=VOICE]...
  [--same-as ROLE=ROLE]...
  [--speaker ROLE=SPEAKER]...
  [--option ROLE:KEY=VALUE]...
  [--default-role ROLE] [--offline] [--refresh]
  -o OUTPUT [--force] [--json]
```

Common engine, target, and language values are required; Readio does not guess them. A bare `--voice ROLE=VOICE` inherits the command engine and target. A full VoiceRender selector such as `--voice narrator=kokoro:v1.0/af_heart` supplies that role's engine and target and overrides those defaults. `--speaker` is mutually exclusive with `--voice` for a role. `--option` repeats for role-specific engine options.

Every discovered role needs a direct voice/speaker binding or an explicit alias. For example, four logical roles can share three physical voices:

```bash
readio profile document create meeting.ssmd.md \
  --engine kokoro --target v1.0 --language en-US \
  --voice narrator=af_heart --voice host=af_sarah \
  --voice guest=am_michael --same-as analyst=guest \
  --default-role narrator -o meeting.renderprofile.toml
```

`--same-as analyst=guest` copies the complete `guest` binding while preserving `analyst` as a separate logical role. Missing, duplicate, unknown, conflicting, or cyclic assignments fail before the final profile is written. Existing output is protected unless `--force` is supplied. Profile serialization and validation remain VoiceRender-owned.

Inspect output can be JSON for tools; it includes `source`, `roles` with block counts, and `default_role_candidate`. Create JSON additionally reports `output`, `discovered_roles`, `bound_roles`, `aliases`, `default_role`, and the VoiceRender `profile_id` when available.

Keep the two artifacts separate: review the generated `*.renderprofile.toml`, then create an intent with `readio intent document create SOURCE --profile PROFILE`. Intent creation without `--profile` gives an actionable next command for SSMD sources, but does not choose voices or create either artifact automatically.

## Direct speech

```bash
readio speak --voice kokoro:v1.0/af_heart --lang en-US "Hello."
readio speak --voice pocket:english_2026-10/kokoro:af_heart --lang en-US "Hello from Pocket Kokoro."
readio speak --profile narrator.renderprofile.toml --role narrator \
  --output greeting.wav --no-play "Hello."
```

Full selectors use `ENGINE:TARGET[/VOICE]`; colons inside `VOICE` are preserved as part of the voice ID. For example, `pocket:english_2026-10/kokoro:af_heart` selects engine `pocket`, target `english_2026-10`, and voice `kokoro:af_heart`. `speak` synthesizes literal text through VoiceRender and plays by default. `--output` writes WAV and `--no-play` skips local playback. Use `--json` for a machine-readable result.

## Pronunciation sources

`--lexicon NAME` and `--g2lex PATH` are repeatable and preserve their supplied order. `--lexicon-data-policy` accepts `auto` or `installed-only`. These options are available on `speak`, `render`, `status`, `profile create`, and `profile role set`. Named-source discovery is separate from synthesis:

```bash
readio lexicons list --engine kokoro --target v1.0 --lang en-US --offline --json
readio lexicons inspect lexhint --engine kokoro --target v1.0 --lang en-US
readio lexicons inspect-file ./custom.g2lex --engine kokoro

readio profile create --engine kokoro --target v1.0 --language en-US \
  --voice af_heart --lexicon lexhint --g2lex ./custom.g2lex \
  --lexicon-data-policy installed-only -o narrator.renderprofile.toml
readio profile role set narrator.renderprofile.toml narrator \
  --engine kokoro --target v1.0 --language en-US --voice af_heart \
  --lexicon lexhint --g2lex ./custom.g2lex -o narrator.updated.renderprofile.toml

readio speak --profile narrator.renderprofile.toml --role narrator \
  --lexicon lexhint --g2lex ./custom.g2lex --no-play "Hello."
readio render article.docx --profile narrator.renderprofile.toml --language en-US \
  --role narrator --lexicon lexhint --g2lex ./custom.g2lex -o article.mp3
```

`lexicons list` and `lexicons inspect` also accept `--offline`, `--refresh`, and `--preference`; `inspect-file` validates a local G2Lex manifest without model initialization. Readio delegates selection and validation to VoiceRender. It does not install lexicons or silently fall back when `installed-only` cannot be satisfied. Use `--offline` for cache-only catalog inspection and `installed-only` when the pronunciation data policy must be restricted to installed data.
`profile create` and `profile role set` accept `--offline` and `--refresh` for VoiceRender binding resolution. `speak` accepts the same flags. `render` uses the selected profile and its data policy, and does not provide a separate lexicon installation command.

For a profile-backed request, the selected role's RenderProfile settings are the base. An explicit pronunciation flag replaces only the corresponding base setting, and unrelated engine options remain intact. If a command also supplies a conflicting generic engine option such as `--engine-option lexicons=...` or `--option lexicons=...`, VoiceRender rejects the conflict. Omitted pronunciation flags preserve the profile's existing settings. In Python, `None` means omitted and an explicit empty collection is passed to VoiceRender as an empty value; the CLI has no separate disable flag.

A single-role profile uses its only/default role. A pronunciation override on a multi-role profile requires `--role` so it cannot change every speaker by accident. `profile document create` has no global pronunciation flags for its multi-role cast; bind or update pronunciation settings with `profile role set` for each intended role.

Profile creation stores VoiceRender's canonical options and pinned G2Lex file references. `speak` and `render` overrides derive a new effective profile without changing the source TOML. `render` passes that profile to UtterPlan projection and VoiceRender through the existing bundle snapshot path. The same canonical profile can reuse its variant and compatible chapter artifacts; changed pronunciation settings select a different profile identity and variant while conversion and compatible compile artifacts remain reusable. A stored G2Lex file whose contents no longer match its pin fails before bundle reuse unless the request supplies an explicit G2Lex override. Use `profile role set` to persist a new pin. Readio does not create a `.readio` directory.

## ONNX Runtime provider controls

```bash
readio runtime status
readio runtime status --json
readio runtime list
readio runtime list --json
readio runtime use cpu
readio runtime use cuda
readio runtime use auto
readio runtime use cuda,cpu
readio runtime reset
```

`runtime status` distinguishes the imported ONNX Runtime distribution/build from its available providers, configured policy, source, and providers resolved for new sessions. `runtime list` lists detected distributions and providers reported by the imported build; its `SELECTED` column is not an active-session report. Provider availability is determined by the imported build. `runtime use` saves a default policy for future compatible sessions and does not install, uninstall, or switch runtime distributions. Environment variables such as `ONNXVOICE_PROVIDER` override saved configuration; `runtime reset` removes the saved preference but does not unset environment variables. An explicit `--engine-option providers=...` or provider set in a RenderProfile overrides the global default. Runtime package/distribution changes are performed outside Readio.

## Dependency diagnostics

```bash
readio doctor
readio doctor --json
```

Doctor reports specialist package versions, VoiceRender engine availability, and compact ONNX Runtime distribution and provider-policy status. A missing or failed runtime is shown with a concise diagnostic instead of crashing the report.

## Verbose diagnostics and timing

Global `-v`/`--verbose` and `-vv` flags are accepted before or after nested commands. `-v` emits INFO diagnostics and elapsed command/stage timings; `-vv` adds DEBUG dispatch and inspection details plus tracebacks for unexpected errors. Diagnostic output is sent to stderr, leaving normal results and JSON on stdout.

## Machine-readable contracts and MCP

CLI JSON uses the versioned public serializer shared with Python and MCP responses. Workflow status and dry-run are presentations of the same canonical plan. Stable reason and error codes are machine-facing; human messages and diagnostic `details` are not protocol fields to parse. See the [Python API guide](api.md) for response schemas, capabilities, cancellation limits, and optional execution reports.

The MCP server is not a CLI subcommand. Install the optional extra with `python -m pip install 'readio[mcp]'`, then launch `python -m readio.mcp.server` under an MCP host using stdio. The server exposes inspection, capability, engine/voice listing, render, and speak tools through `readio.api`. Render requires explicit paths and respects `--rebuild-from` and `--replace-output` semantics through request fields; blocked plans are returned without calling `Readio.render()`. The adapter introduces no hidden state or background service.

```bash
readio -v status novel.ssmd-bundle --profile narrator.renderprofile.toml
readio -vv render novel.epub --bundle novel.ssmd-bundle --profile narrator.renderprofile.toml --dry-run
```

`--no-progress` suppresses progress callbacks only; verbose diagnostics and timing remain enabled. Timings use a monotonic clock and are not persisted.

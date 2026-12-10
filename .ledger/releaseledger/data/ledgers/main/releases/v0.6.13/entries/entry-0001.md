---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 2
entry_id: entry-0001
release_version: v0.6.13
kind: fixed
summary: Fixed MiMo preflight failures by raising the VoiceRender minimum to 0.2.14
status: accepted
audience: null
scopes: []
source_refs:
  - tl:task-0027
paths:
  - pyproject.toml
  - tests/test_packaging_metadata.py
  - .github/workflows/tests.yml
  - .github/workflows/audio-e2e.yml
issues: []
prs: []
sources: []
contributors: []
breaking: false
internal: false
order: 1
---

Raised Readio's VoiceRender dependency floor from 0.2.13 to 0.2.14.
VoiceRender 0.2.14 contains the MiMo preflight fix for engines that expose
only non-authoritative local request measurements. This prevents MiMo local
character counts from being rejected as invalid capacity measurements before
synthesis.

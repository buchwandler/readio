---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 2
entry_id: entry-0002
release_version: v0.6.12
kind: fixed
summary: Fixed speech preflight diagnostics and raised VoiceRender minimum to 0.2.13
status: accepted
audience: null
scopes: []
source_refs:
  - tl:task-0026
paths:
  - readio/speech.py
  - tests/test_speech.py
  - pyproject.toml
  - uv.lock
  - README.md
  - .github/workflows/tests.yml
  - .github/workflows/audio-e2e.yml
issues: []
prs: []
sources: []
contributors: []
breaking: false
internal: false
order: 2
---

Raised the VoiceRender dependency floor to 0.2.13 for engines without authoritative request measurement. Added the Mimo install extra and bounded handling of render-time preflight replan feedback.

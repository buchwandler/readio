---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0001
release_version: v0.6.14
kind: changed
summary: Changed minimum VoiceRender and AudioCompose versions to 0.2.15 and 0.3.13
status: accepted
audience: null
scopes: []
source_refs:
  - git:881cefbc3af791bfad24021c14c7c2376266aedf
paths:
  - .github/workflows/audio-e2e.yml
  - .github/workflows/tests.yml
  - pyproject.toml
  - tests/test_packaging_metadata.py
  - tests/test_speech.py
  - tests/test_speech_cross_package_integration.py
  - uv.lock
issues: []
prs: []
sources:
  - git:881cefbc3af791bfad24021c14c7c2376266aedf
contributors:
  - "@holgern"
breaking: false
internal: false
order: 1
---

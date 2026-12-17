---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0002
release_version: v0.6.14
kind: fixed
summary: Fixed VoiceRender failure reporting and progress event normalization
status: accepted
audience: null
scopes: []
source_refs:
  - git:ba63229232085d3cac35fb8401543813dbf26d80
paths:
  - docs/api.md
  - readio/integrations/voicerender.py
  - readio/progress.py
  - readio/status.py
  - tests/test_native_voicerender_dispatch.py
  - tests/test_render_workflow.py
  - tests/test_speech_cross_package_integration.py
  - tests/test_status.py
  - tests/test_workflow.py
issues: []
prs: []
sources:
  - git:ba63229232085d3cac35fb8401543813dbf26d80
contributors:
  - "@holgern"
breaking: false
internal: false
order: 2
---

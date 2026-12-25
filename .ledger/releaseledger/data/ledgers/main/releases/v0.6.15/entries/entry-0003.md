---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0003
release_version: v0.6.15
kind: added
summary:
  Added named lexicons and local G2Lex pronunciation files for speech, profiles
  and rendering
status: accepted
audience: null
scopes: []
source_refs:
  - git:e48e4bbaf3d59385c267bf550d9ea8679365e5a9
paths:
  - .github/workflows/audio-e2e.yml
  - .github/workflows/tests.yml
  - docs/api.md
  - docs/cli.md
  - pyproject.toml
  - readio/api/__init__.py
  - readio/api/service.py
  - readio/api/types.py
  - readio/cli.py
  - readio/cli_control.py
  - readio/integrations/voicerender.py
  - readio/profiles.py
  - readio/render_workflow.py
  - readio/speech.py
  - tests/test_cli_control.py
  - tests/test_control_api.py
  - tests/test_intent_request_bridge.py
  - tests/test_packaging_metadata.py
  - tests/test_pronunciation_api.py
  - tests/test_pronunciation_options.py
  - tests/test_render_workflow.py
  - tests/test_render_workflow_persistent.py
  - tests/test_speech.py
issues: []
prs: []
sources:
  - git:e48e4bbaf3d59385c267bf550d9ea8679365e5a9
contributors:
  - "@holgern"
breaking: false
internal: false
order: 3
---

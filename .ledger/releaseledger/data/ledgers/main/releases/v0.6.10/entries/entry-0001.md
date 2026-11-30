---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0001
release_version: v0.6.10
kind: added
summary:
  Added source-aware voice profiles, speech-profile management, speech inventory,
  and channel metadata on speech results
status: accepted
audience: null
scopes: []
source_refs:
  - git:b0f32b5477de191d80471534a8cc15bc06405a7a
paths:
  - .github/workflows/tests.yml
  - docs/api.md
  - docs/architecture.md
  - pyproject.toml
  - readio/api/__init__.py
  - readio/api/serialization.py
  - readio/api/service.py
  - readio/api/types.py
  - readio/profiles.py
  - readio/speech_profiles.py
  - tests/test_packaging_metadata.py
  - tests/test_public_package_api_contract.py
  - tests/test_public_serialization_contract.py
  - tests/test_speech_profiles.py
  - tests/test_voice_profile_api.py
issues: []
prs: []
sources:
  - git:b0f32b5477de191d80471534a8cc15bc06405a7a
contributors:
  - "@holgern"
breaking: false
internal: false
order: 1
---

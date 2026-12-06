---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0001
release_version: v0.6.11
kind: fixed
summary:
  Fixed speech planning to use the profile language and report missing required
  spaCy models
status: accepted
audience: null
scopes: []
source_refs:
  - git:557217a6f205b18c9fd0bc789168a39530cd905b
paths:
  - readio/integrations/utterplan.py
  - readio/speech.py
  - tests/test_speech.py
issues: []
prs: []
sources:
  - git:557217a6f205b18c9fd0bc789168a39530cd905b
contributors:
  - "@holgern"
breaking: false
internal: false
order: 1
---

---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0002
release_version: v0.6.17
kind: fixed
summary:
  Fixed render failures by automatically replanning affected chapters when
  render preflight reports capacity limits
status: accepted
audience: null
scopes: []
source_refs:
  - git:adc0f5d44e9c02836e7d1a1418d79e8f9c640be5
paths:
  - readio/pipeline.py
  - readio/integrations/voicerender.py
  - readio/integrations/utterplan.py
issues: []
prs: []
sources: []
contributors: []
breaking: false
internal: false
order: 2
---

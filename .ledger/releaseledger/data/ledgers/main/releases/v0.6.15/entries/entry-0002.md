---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0002
release_version: v0.6.15
kind: changed
summary:
  Changed persistent bundle reuse to check conversion settings and protect
  edited content from replacement
status: accepted
audience: null
scopes: []
source_refs:
  - git:f829b7d94a3a12c569e0872c3fc603254aa1ea31
paths:
  - docs/api.md
  - docs/cli.md
  - readio/integrations/ssmdconvert.py
  - readio/render_workflow.py
  - readio/workspace.py
  - tests/test_native_workspace.py
  - tests/test_render_workflow.py
  - tests/test_render_workflow_persistent.py
  - tests/test_workflow.py
issues: []
prs: []
sources:
  - git:f829b7d94a3a12c569e0872c3fc603254aa1ea31
contributors:
  - "@holgern"
breaking: false
internal: false
order: 2
---

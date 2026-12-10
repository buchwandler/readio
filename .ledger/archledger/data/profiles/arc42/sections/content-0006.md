---
schema_version: 4
id: content-0006
kind: content
type: section
section: runtime_view
title: Runtime View
order: 60
status: accepted
version: 2
body_format: markdown
---

A typical render converts source with SSMDConvert, compiles and projects a plan with UtterPlan, renders speech with VoiceRender, composes audio with AudioCompose and optionally exports it with AudioExport. Readio preserves the exact UtterPlan variant across downstream stages. SSMDConvert's bundle manifest distinguishes books from documents; specialists own kind-sensitive behavior. Persistent book conversion includes the complete source inventory while selected chapters scope downstream work.

`Readio.inspect()` is read-only. Execution forwards synchronous stage progress; reused stages report reuse without specialist work. AudioExport exposes no progress callback, so export progress is indeterminate. Temporary workspaces are cleaned up after success or failure. Direct speech uses VoiceRender without conversion, planning, composition or export.

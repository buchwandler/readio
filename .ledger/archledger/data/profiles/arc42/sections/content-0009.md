---
schema_version: 4
id: content-0009
kind: content
type: section
section: architecture_decisions
title: Architecture Decisions
order: 90
status: accepted
version: 2
body_format: markdown
---

The implemented design uses one canonical request and planner for CLI, API and MCP rather than separate orchestrators. Intent and RenderProfile are distinct, and the specialist packages retain ownership of their formats and validation. These are descriptions of current design, not independently recorded decision histories.

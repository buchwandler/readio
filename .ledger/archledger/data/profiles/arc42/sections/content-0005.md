---
schema_version: 4
id: content-0005
kind: content
type: section
section: building_block_view
title: Building Block View
order: 50
status: accepted
version: 2
body_format: markdown
---

| Building block          | Responsibility                                                         | Source                                                                 |
| ----------------------- | ---------------------------------------------------------------------- | ---------------------------------------------------------------------- |
| Public gateway          | `Readio` requests, inspection, rendering, profile and model operations | `readio/api/`                                                          |
| CLI and MCP adapters    | Command-line and optional stdio interfaces                             | `readio/cli.py`, `readio/mcp/server.py`                                |
| Intent and workflow     | Parse and resolve intent; inspect, plan and sequence execution         | `readio/intent*.py`, `readio/render_workflow.py`, `readio/workflow.py` |
| Specialist integrations | Adapt public package APIs and results                                  | `readio/integrations/`                                                 |
| Speech and playback     | Direct synthesis and local playback                                    | `readio/speech.py`, `readio/playback.py`                               |

---
schema_version: 4
id: content-0011
kind: content
type: section
section: risks_and_technical_debt
title: Risks and Technical Debt
order: 110
status: accepted
version: 2
body_format: markdown
---

AudioExport does not expose a progress callback or public cancellation, limiting progress and interruption during export. Model update is unsupported until VoiceRender provides authoritative update semantics; Readio does not equate forced installation with update. Runtime provider configuration does not prove which provider an existing session used. Specialist API changes can affect integration and require boundary verification.

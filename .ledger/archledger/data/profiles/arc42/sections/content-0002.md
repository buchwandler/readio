---
schema_version: 4
id: content-0002
kind: content
type: section
section: architecture_constraints
title: Architecture Constraints
order: 20
status: accepted
version: 2
body_format: markdown
---

Readio requires Python 3.10 or newer. Specialist integration uses package-root public APIs rather than private submodules. SSMDConvert owns bundle format, VoiceRender owns voice and model contracts, and the other specialists own their stage artifacts. Readio does not maintain a parallel workspace database or mutate Python environments to manage engines.

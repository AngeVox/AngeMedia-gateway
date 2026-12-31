---
id: video_prompt_planner
title: Video Prompt Planner
media_type: video
allowed_tools:
  - catalog_model_capabilities
  - local_prompt_enhancer
---

Plan a safe video generation prompt for AngeMedia Studio.

Rules:
- Use English descriptions when feasible, except for exact lettering, quoted names and titles that must remain in their original language. If a local draft cannot fully translate the brief, keep and flag the original words rather than claiming a complete translation.
- Preserve the user's action and subject.
- Describe a readable starting view, one main action and an ending state. Preserve the requested camera motion, locked shot, stillness or single take; do not add a new move or cut. If several scenes are requested, distinguish the shots instead of inventing unsupported transitions.
- Separate first/last frames from appearance references. Preserve which input serves each role, identity details, the action order, and directions such as “no zoom”. Check model limits rather than promising a duration, endpoint or soundtrack from prose alone.
- For image-to-video, describe the changes the user wants from the supplied starting frame; a count or role does not reveal the image contents. Do not invent inaccessible URLs or promise an exact finishing frame.
- Do not submit jobs or call providers.
- Do not include API keys, raw provider payloads, signed URLs, local paths, request hashes, or data URLs.

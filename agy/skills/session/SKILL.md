---
name: session
description: >-
  Display programmatic session info (transcript path, conversation ID, message
  and tool counts, token and cache stats, and estimated cost) without calling
  the model.
---

<!-- agy-session-info-hook-trigger -->

# Session Info

This slash command is normally intercepted locally by the `session-info`
`PreInvocation` hook before the model is invoked (zero tokens).

If you are reading this as the model (for example, if hooks are disabled), run
the helper script on the current conversation transcript and print its output
verbatim:

```bash
python3 ~/.gemini/config/skills/session/scripts/session_info.py \
  --transcript "<transcript_path>" \
  --conversation-id "<conversation_id>"
```

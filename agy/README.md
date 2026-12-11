# Antigravity (`agy`) Config

Portable global skills and lifecycle hooks for Antigravity (`agy`).

## Install / Sync on a machine

```bash
./agy/install.sh
```

This symlinks:
- `agy/hooks.json` → `~/.gemini/config/hooks.json`
- `agy/skills/*` → `~/.gemini/config/skills/*`

Existing non-symlink files are backed up with a `.bak.<timestamp>` suffix before linking. After `git pull`, updates to existing skills/hooks apply automatically; re-run `./agy/install.sh` if you add a new skill directory. Start a new `agy` session for `hooks.json` changes to take effect.

## Included

- **`/session`** (`skills/session` + `PreInvocation` hook): prints current session transcript file, conversation ID, model, duration, message/tool counts, token & cache hit stats, and estimated API-equivalent cost without calling the model (zero tokens).
  - Optional: add custom USD/1M token rates in `agy/skills/session/pricing.json` (keys: `input`, `cache_read`, `output`).

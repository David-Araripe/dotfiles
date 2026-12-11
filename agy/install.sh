#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_DIR="${HOME}/.gemini/config"

mkdir -p "${TARGET_DIR}/skills"

link_item() {
  local src="$1"
  local dst="$2"

  if [ -e "${dst}" ] && [ ! -L "${dst}" ]; then
    local backup="${dst}.bak.$(date +%Y%m%d%H%M%S)"
    echo "Backing up existing ${dst} -> ${backup}"
    mv "${dst}" "${backup}"
  fi

  ln -sfn "${src}" "${dst}"
  echo "Linked ${dst} -> ${src}"
}

if [ -f "${SCRIPT_DIR}/hooks.json" ]; then
  link_item "${SCRIPT_DIR}/hooks.json" "${TARGET_DIR}/hooks.json"
fi

if [ -d "${SCRIPT_DIR}/skills" ]; then
  for skill_dir in "${SCRIPT_DIR}/skills"/*; do
    [ -d "${skill_dir}" ] || continue
    skill_name="$(basename "${skill_dir}")"
    link_item "${skill_dir}" "${TARGET_DIR}/skills/${skill_name}"
  done
fi

echo "Done. Start a new agy session for hook changes to take effect."

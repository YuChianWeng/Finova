#!/bin/zsh
set -eu
cd -- "$(dirname -- "$0")"
/usr/bin/shortcuts sign --mode anyone \
  --input "Finova-Menu-v2-unsigned.shortcut" \
  --output "Finova-Menu-v2.shortcut"
open -R "Finova-Menu-v2.shortcut"

#!/usr/bin/env bash
set -euo pipefail

project_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
component_dir="$project_dir/custom_components/ambilight_room_sync"
host=${HA_SSH_HOST:?Set HA_SSH_HOST to the SSH host alias}
address=${HA_SSH_ADDRESS:?Set HA_SSH_ADDRESS to the Home Assistant server address}

tar -C "$component_dir" --exclude=__pycache__ --exclude='*.pyc' -cf - . |
    ssh -F "$HOME/.ssh/config" -o BatchMode=yes -o ConnectTimeout=5 \
        -o StrictHostKeyChecking=yes -o "HostName=$address" "$host" '
        set -eu
        docker exec -i homeassistant sh -c '"'"'
            set -eu
            component=/config/custom_components/ambilight_room_sync
            backup=$(mktemp -d /config/ambilight-sync-backup.XXXXXX)
            mkdir -p "$backup/staged"
            tar -xf - -C "$backup/staged"
            mv "$component" "$backup/previous"
            if ! mv "$backup/staged" "$component"; then
                mv "$backup/previous" "$component"
                exit 1
            fi
            if ! python -m homeassistant --script check_config --config /config; then
                mv "$component" "$backup/rejected"
                mv "$backup/previous" "$component"
                exit 1
            fi
            printf "Rollback copy: %s/previous\n" "$backup"
        '"'"'
        docker restart --timeout 30 homeassistant
    '

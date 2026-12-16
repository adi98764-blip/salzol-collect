#!/usr/bin/env bash
# סל זול - optional: starts the hourly-prices run on GitHub every hour from this server, because GitHub delays
# or drops its own scheduled runs. Needs /etc/salzol-trigger-token: a fine-grained GitHub token for
# adi98764-blip/salzol-collect only, with "Actions: read and write" and nothing else (chmod 600).
# Install:  sudo cp trigger.sh /usr/local/bin/salzol-trigger && sudo chmod 755 /usr/local/bin/salzol-trigger
#           echo '20 7-21 * * * root /usr/local/bin/salzol-trigger' | sudo tee /etc/cron.d/salzol   (server clock: Israel time)
set -eu
TOKEN=$(cat /etc/salzol-trigger-token)
curl -fsS -X POST -H "Authorization: Bearer $TOKEN" -H "Accept: application/vnd.github+json" \
  https://api.github.com/repos/adi98764-blip/salzol-collect/actions/workflows/hourly-prices.yml/dispatches \
  -d '{"ref":"main"}'

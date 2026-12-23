#!/usr/bin/env bash
# TokenLens top-bar plugin (Argos/BitBar): cache-only status feed.
# Refreshes every 1 minute and when the menu opens — never scans.
# The scan itself is a separate systemd timer (tokenlens-scan.timer).
exec /home/sakib/tokenlens/tokenlens status --argos

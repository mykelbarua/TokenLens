#!/usr/bin/env bash
# Argos re-reads the cache every minute and when the dropdown opens.
program="$HOME/tokenlens/tokenlens"
if [[ ! -x "$program" ]]; then
    printf '%s\n' 'TokenLens | iconName=dialog-warning-symbolic' '---' 'TokenLens is not installed' 'Retry | refresh=true'
    exit 0
fi
if ! result=$("$program" status --argos); then
    printf '%s\n' 'TokenLens | iconName=dialog-warning-symbolic' '---' 'Could not read the usage cache' 'Retry | refresh=true'
    exit 0
fi
printf '%s\n' "$result"

#!/bin/sh
set -eu
cd "$(dirname "$0")/app"
umask 077
trap '' PIPE
if [ ! -f settings.py ]; then
    echo "Copy settings.example.py to app/settings.py first." >&2
    exit 1
fi
case "${1:-check}" in
    test|telegram-test) exec micropython -X heapsize=1536K selftest.py "$1" ;;
    pair|bot) exec micropython -X heapsize=1536K tg_console.py "$1" ;;
    check|preview|serve) exec micropython -X heapsize=1536K main.py "${1:-check}" ;;
    *) echo "Usage: sh run.sh [check|test|preview|serve|telegram-test|pair|bot]" >&2; exit 2 ;;
esac

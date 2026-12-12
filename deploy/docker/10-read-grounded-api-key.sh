#!/bin/sh
set -eu
LC_ALL=C
export LC_ALL

if [ -z "${GROUNDED_API_KEY_FILE:-}" ]; then
    return 0
fi

if [ -n "${GROUNDED_API_KEY:-}" ]; then
    echo "Set only one of GROUNDED_API_KEY or GROUNDED_API_KEY_FILE." >&2
    exit 1
fi

if [ ! -r "$GROUNDED_API_KEY_FILE" ]; then
    echo "GROUNDED_API_KEY_FILE is not readable." >&2
    exit 1
fi

exec 3<"$GROUNDED_API_KEY_FILE"
secret=
if ! IFS= read -r secret <&3 && [ -z "$secret" ]; then
    echo "GROUNDED_API_KEY_FILE must contain one URL-safe key." >&2
    exit 1
fi
if IFS= read -r extra <&3; then
    echo "GROUNDED_API_KEY_FILE must contain only one key line." >&2
    exit 1
fi
exec 3<&-

carriage_return=$(printf '\r')
case "$secret" in
    *"$carriage_return") secret=${secret%"$carriage_return"} ;;
esac

case "$secret" in
    *[!A-Za-z0-9._~+-]*)
        echo "GROUNDED_API_KEY_FILE must contain a URL-safe key." >&2
        exit 1
        ;;
esac
if [ "${#secret}" -lt 32 ] || [ "${#secret}" -gt 512 ]; then
    echo "GROUNDED_API_KEY_FILE must contain between 32 and 512 key characters." >&2
    exit 1
fi

GROUNDED_API_KEY=$secret
export GROUNDED_API_KEY

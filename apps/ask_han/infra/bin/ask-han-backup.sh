#!/usr/bin/env bash
# Consistent online backup of the questions DB and, if present, "<db>.analytics".
# Uses sqlite3 ".backup" (safe with WAL and a live writer); never cp the files.
# Env: ASK_HAN_DB (required), BACKUP_DIR (default /var/backups/ask-han), BACKUP_KEEP_DAYS (default 14).
# Keep BACKUP_KEEP_DAYS <= the purge --days window, or purged data survives in backups.
set -euo pipefail
umask 077
db="${ASK_HAN_DB:?ASK_HAN_DB must be set}"
dir="${BACKUP_DIR:-/var/backups/ask-han}"
keep="${BACKUP_KEEP_DAYS:-14}"
case "$dir" in
	*"'"*) echo "BACKUP_DIR must not contain single quotes" >&2; exit 1 ;;
esac
case "$keep" in
	"" | *[!0-9]*) echo "BACKUP_KEEP_DAYS must be a non-negative integer" >&2; exit 1 ;;
esac
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$dir"
chmod 700 "$dir"

# $1 = source db, $2 = label
backup_one() {
	local src="$1" label="$2" tmp out
	if [ ! -f "$src" ]; then
		echo "skip $label: $src not found" >&2
		return 0
	fi
	tmp="$dir/.$label-$stamp.tmp"
	out="$dir/$label-$stamp.sqlite3.gz"
	rm -f "$tmp" "$tmp.gz"
	sqlite3 "$src" ".timeout 30000" ".backup '$tmp'"
	if [ "$(sqlite3 "$tmp" 'PRAGMA integrity_check;')" != "ok" ]; then
		echo "integrity_check failed: $label" >&2
		rm -f "$tmp"
		return 1
	fi
	gzip -9 "$tmp"
	chmod 600 "$tmp.gz"
	mv "$tmp.gz" "$out"
	echo "wrote $out"
}

backup_one "$db" questions
backup_one "$db.analytics" analytics
find "$dir" -maxdepth 1 -type f \( -name 'questions-*.gz' -o -name 'analytics-*.gz' -o -name '.*.tmp*' \) -mtime "+$keep" -delete

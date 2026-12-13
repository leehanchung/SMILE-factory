#!/bin/sh
# Run under the Makefile's exclusive directory lock on the Docker host.
set -eu

fail() {
    echo "$1" >&2
    exit 1
}

# Inspect the immutable image ID, never a mutable tag or a container label.
owner_gate() {
    id=$(docker container inspect -f '{{.Image}}' "$1" 2>/dev/null) || return 1
    docker image inspect -f '{{with .Config.Labels}}{{index . "org.smile-factory.delulu.owner-gate"}}{{end}}' "$id" 2>/dev/null
}

restart_policy() {
    docker update --restart="$2" "$1" >/dev/null 2>&1 || fail "Could not set Docker restart policy."
    policy=$(docker container inspect -f '{{.HostConfig.RestartPolicy.Name}}' "$1" 2>/dev/null) \
        || fail "Could not verify Docker restart policy."
    [ "$policy" = "$2" ] || fail "Docker restart policy did not change as requested."
}

# Always try to stop the legacy process, even when Docker rejects the policy
# change. No further rollout is safe until both conditions are verified.
quiesce_legacy() {
    failed=false
    docker update --restart=no "$1" >/dev/null 2>&1 || failed=true
    running=$(docker container inspect -f '{{.State.Running}}' "$1" 2>/dev/null) || failed=true
    case "$running" in true|false) ;; *) failed=true ;; esac
    if [ "$running" != false ] || "$failed"; then
        docker stop "$1" >/dev/null 2>&1 || failed=true
    fi
    state=$(docker container inspect -f '{{.State.Running}} {{.HostConfig.RestartPolicy.Name}}' "$1" 2>/dev/null) \
        || fail "Cannot verify legacy shutdown. Check the bot before retrying."
    if "$failed" || [ "$state" != "false no" ]; then
        fail "Legacy shutdown failed. Verify the bot is stopped and restarts are disabled."
    fi
}

mode=$1
# v1 gated Discord requests but still trusted pre-owner session and repository state.
required_gate=v2
tmp=
candidate=
previous=
legacy=false
restore=false
renamed=false
rollback() {
    trap - EXIT HUP INT TERM
    if [ -n "$tmp" ]; then
        rm -f "$tmp/iid"
        rmdir "$tmp"
    fi
    # Only remove our own candidate. Never remove the persistent data volume.
    if [ -n "$candidate" ]; then
        docker rm -f "$candidate" >/dev/null || fail "Candidate removal failed. Check both containers."
    fi
    if "$renamed"; then
        docker rename "$previous" "$BOT_NAME" || fail "Previous container needs manual recovery."
        if "$legacy"; then
            echo "Legacy bot left stopped. Retry a reviewed deploy." >&2
        fi
    fi
    if "$restore"; then
        docker start "$previous" >/dev/null || fail "Previous container needs a manual restart."
        echo "Restarted the previous container." >&2
    fi
}
trap rollback EXIT
trap 'exit 1' HUP INT TERM

if [ "$mode" != image ]; then
    names=$(docker container ls -a --format '{{.Names}}')
    if echo "$names" | grep -Fxq -- "$BOT_NAME"; then
        previous=$(docker container inspect -f '{{.Id}}' "$BOT_NAME")
        [ -n "$previous" ] || fail "Cannot verify the previous container ID."
        if ! marker=$(owner_gate "$previous"); then
            if [ "$mode" = deploy ]; then quiesce_legacy "$previous"; fi
            fail "Cannot verify the previous bot image."
        fi
        if [ "$marker" != "$required_gate" ]; then
            [ "$mode" = deploy ] || fail "A legacy bot requires a reviewed deploy."
            legacy=true
            quiesce_legacy "$previous"
        fi
    fi
    if echo "$names" | grep -Fxq -- "$BOT_NAME-previous"; then
        fail "Previous container still exists. Check the last rollout before retrying."
    fi
    for file in "$ENV_FILE" "$MODAL_TOML"; do
        [ -f "$file" ] && [ -r "$file" ] || fail "Missing or unreadable bot configuration."
    done
fi

tmp=$(mktemp -d)
case "$mode" in
    deploy|image)
        # Replacing :latest during BuildKit export can fail with AlreadyExists.
        # Use only the exact image from this build, with no registry fallback.
        docker build --iidfile "$tmp/iid" .
        image=$(cat "$tmp/iid")
        echo "$image" | grep -Eq '^sha256:[0-9a-f]{64}$' || fail "Missing Docker image ID."
        if [ "$mode" = image ]; then
            docker image tag "$image" "${IMAGE:-delulu-discord}"
            exit 0
        fi
        ;;
    restart)
        image=${IMAGE:-delulu-discord}
        if [ -z "$IMAGE" ] && [ -n "$previous" ]; then
            image=$(docker container inspect -f '{{.Image}}' "$previous")
        fi
        ;;
    *) fail "Unknown deployment mode." ;;
esac

# Keep a verified owner-gated bot running until the candidate passes these checks.
# Docker can print malformed env lines, so don't forward create errors to CI.
created=$(docker create --pull=never --name "$BOT_NAME-candidate" \
    --restart=no --log-driver=journald --env-file "$ENV_FILE" \
    --mount "type=bind,src=$MODAL_TOML,dst=/root/.modal.toml,readonly" \
    -v "$DATA_VOLUME:/data" "$image" 2>/dev/null) || fail "Could not create bot candidate."
candidate=$created
[ -n "$candidate" ] || fail "Missing Docker container ID."
marker=$(owner_gate "$candidate") || fail "Cannot verify the candidate bot image."
[ "$marker" = "$required_gate" ] || fail "Refusing an image without the current owner gate."

if [ -n "$previous" ]; then
    if "$legacy"; then
        # Refuse a handover if the legacy state changed during the build.
        state=$(docker container inspect -f '{{.State.Running}} {{.HostConfig.RestartPolicy.Name}}' "$previous" 2>/dev/null) || state=
        if [ "$state" != "false no" ]; then
            quiesce_legacy "$previous"
            fail "Legacy bot state changed during the build."
        fi
    else
        running=$(docker container inspect -f '{{.State.Running}}' "$previous")
        case "$running" in true|false) ;; *) fail "Cannot verify current bot state." ;; esac
        if [ "$running" = true ]; then
            restore=true
            docker stop "$previous" >/dev/null 2>&1 || fail "Could not stop previous bot."
        fi
    fi
    docker rename "$previous" "$BOT_NAME-previous"
    renamed=true
fi

docker rename "$candidate" "$BOT_NAME"
docker start "$candidate" >/dev/null 2>&1 || fail "Could not start candidate bot."
# Check only this container's fresh Discord handshake. Keep its logs out of CI.
attempt=0
while :; do
    ready=false
    if docker logs "$candidate" 2>/dev/null | grep -Fq 'bot.ready'; then
        ready=true
    fi
    state=$(docker container inspect -f '{{.State.Running}} {{.RestartCount}}' "$candidate")
    [ "$state" = "true 0" ] || fail "Bot exited or restarted during startup."
    if "$ready"; then break; fi
    [ "$attempt" -lt 30 ] || fail "Discord readiness timed out."
    attempt=$((attempt + 1))
    sleep 2
done

# Only a verified, ready candidate may be restarted by the Docker daemon.
restart_policy "$candidate" unless-stopped
state=$(docker container inspect -f '{{.State.Running}} {{.RestartCount}}' "$candidate")
[ "$state" = "true 0" ] || fail "Bot exited or restarted during handover."

# Commit the handover before removing the old container.
trap - HUP INT TERM
candidate=
renamed=false
restore=false
if [ -n "$previous" ]; then
    docker rm "$previous" >/dev/null
fi
echo "Discord bot ready."

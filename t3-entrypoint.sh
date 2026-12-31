#!/bin/sh
set -eu

# Serialize initial provisioning when commands share a persistent home.
mkdir -p "$HOME/.cache"
exec 9>"$HOME/.cache/t3-image-seed.lock"
flock 9

# No server/agent starts until the persistent SDK and harness installation is ready.
PATH=/opt/agent-tools/bin:/usr/local/bin:/usr/bin:/bin /usr/local/bin/provision-tools >&2

# Seed only missing caches. Credentials and deliberate user tool overrides stay intact.
if ! cmp -s /opt/toolchain/corepack.versions "$COREPACK_HOME/.image-ready"; then
    corepack install --global /opt/toolchain/corepack.tgz >&2
    # pnpm's package fetches its native executable on first use, beyond Corepack's archive.
    /opt/agent-tools/bin/pnpm --version >&2
    /opt/agent-tools/bin/yarn --version >&2
    cp /opt/toolchain/corepack.versions "$COREPACK_HOME/.image-ready"
fi

browser_version=$(cat /opt/t3-browser/version)
browser_root="$T3CODE_HOME/tools/chrome-headless-shell/linux64"
mkdir -p "$browser_root"
if [ ! -e "$browser_root/$browser_version" ]; then
    staging=$(mktemp -d "$browser_root/.seed-XXXXXX")
    trap 'rm -rf "$staging"' EXIT
    cp -a /opt/t3-browser/. "$staging/"
    mv "$staging" "$browser_root/$browser_version"
    trap - EXIT
fi

runtime="$T3CODE_HOME/runtime"
state="$runtime/service-state.json"
if [ ! -f "$state" ]; then
    version=$(cat /opt/t3/version)
    mkdir -p "$runtime/versions"
    staging=$(mktemp -d "$runtime/versions/.seed-XXXXXX")
    trap 'rm -rf "$staging"' EXIT
    cp -a /opt/t3/. "$staging/"
    if [ ! -d "$runtime/versions/$version" ]; then
        mv "$staging" "$runtime/versions/$version"
    fi
    rm -rf "$staging"
    trap - EXIT
    jq -n --arg version "$version" '{protocol: 3, activeVersion: $version}' > "$runtime/.service-state.tmp"
    mv "$runtime/.service-state.tmp" "$state"
fi

# Containers cannot inhibit host sleep. Disable T3's desktop keep-awake feature,
# including for existing homes and runtimes selected through T3's updater.
settings="$T3CODE_HOME/userdata/settings.json"
mkdir -p "$(dirname "$settings")"
if [ ! -f "$settings" ] || ! jq -e '.keepAwakeWhileAgentsWork == false' "$settings" > /dev/null; then
    staging=$(mktemp "$(dirname "$settings")/.settings-XXXXXX")
    trap 'rm -f "$staging"' EXIT
    if [ -f "$settings" ]; then
        jq '.keepAwakeWhileAgentsWork = false' "$settings" > "$staging"
    else
        printf '%s\n' '{"keepAwakeWhileAgentsWork":false}' > "$staging"
    fi
    mv "$staging" "$settings"
    trap - EXIT
fi
flock -u 9
exec 9>&-

# Resolve the active runtime on every invocation, including after a UI update.
version=$(jq -er '.activeVersion | select(test("^[0-9]+\\.[0-9]+\\.[0-9]+([-+][0-9A-Za-z.+-]+)?$"))' "$state")
executable="$runtime/versions/$version/t3"
if [ "$(cat "$runtime/versions/$version/.install-complete")" != "$version" ]; then
    echo "Incomplete T3 runtime: $version" >&2
    exit 1
fi

if [ "$#" -eq 0 ]; then
    # Persistent /tmp volumes accumulate stale temp files across long uptimes.
    # Clean files and emptied directories older than T3_TMP_RETENTION_DAYS before
    # starting the server, matching Linux's tmpfiles retention (0 disables).
    retention_days=${T3_TMP_RETENTION_DAYS:-10}
    case "$retention_days" in
        ''|*[!0-9]*)
            echo "Invalid T3_TMP_RETENTION_DAYS: $retention_days" >&2
            exit 1
            ;;
        0) ;;
        *)
            scratch_dir=${T3_SCRATCH_DIR:-/tmp}
            if [ -d "$scratch_dir" ]; then
                /usr/bin/python3 - "$scratch_dir" "$retention_days" <<'PY' || true
import os, stat, sys, time
root, days = sys.argv[1], int(sys.argv[2])
cutoff = time.time() - days * 86400
uid = os.getuid()
dir_mtimes = {}
for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
    for d in list(dirnames):
        p = os.path.join(dirpath, d)
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode):
            dirnames.remove(d)
            if st.st_uid == uid and st.st_mtime < cutoff:
                try:
                    os.unlink(p)
                except OSError:
                    pass
        elif st.st_uid == uid:
            dir_mtimes[p] = st.st_mtime
        else:
            dirnames.remove(d)
for dirpath, dirnames, filenames in os.walk(root, topdown=False, followlinks=False):
    for name in filenames:
        p = os.path.join(dirpath, name)
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if st.st_uid == uid and (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)) and st.st_mtime < cutoff:
            try:
                os.unlink(p)
            except OSError:
                pass
    if dirpath != root and dir_mtimes.get(dirpath, cutoff) < cutoff:
        try:
            os.rmdir(dirpath)
        except OSError:
            pass
PY
            fi
            ;;
    esac
    set -- __service-launcher
fi
check-tools > /dev/null
exec "$executable" "$@"

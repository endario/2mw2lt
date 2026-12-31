# Pinned Node and uv for the host installers and Darwin's user-local CI bootstrap.
# The caller supplies $TMP and, for a user-local install, the destination.
fetch() {  # <url> <sha256> <out>
  # An <out> already holding the pinned bytes is kept: a CI host's runners share one package path.
  if [ -f "$3" ] && sha_ok "$2" "$3"; then return; fi
  local url=$1 via= cache= cached= temp
  # RUNTIME_ARCHIVE_CACHE, when set, is a directory of archives named by digest, shared by a host's
  # runners. A hit is copied out and checked against the digest before it is used, then touched so
  # its mtime is its last read; a corrupt entry is dropped and downloaded again. A fill is written
  # under a temporary name in the same directory and moved into place, so a concurrent reader
  # sees no entry or the whole archive, never part of one. Entries unread for 30 days are pruned.
  if [ -n "${RUNTIME_ARCHIVE_CACHE:-}" ] && runtime_archive_cache_name "$2"; then
    cache=${RUNTIME_ARCHIVE_CACHE%/}
    if [ -n "$cache" ]; then
      cached=$cache/$2
      prune_runtime_archive_cache "$cache"
      if [ -f "$cached" ]; then
        if cp "$cached" "$3" 2>/dev/null; then
          if sha_ok "$2" "$3"; then
            touch "$cached" 2>/dev/null || true
            return
          fi
          echo "runtime: archive cache entry $2 did not match its digest; dropped" >&2
          rm -f "$cached"
        fi
        rm -f "$3"
      fi
    fi
  fi
  # RUNTIME_MIRROR_BASE, when set, serves the same pinned bytes: the origin's host and path are
  # asked for under it — https://go.dev/dl/x becomes <base>/go.dev/dl/x — and the digest check
  # below is the same either way. Provenance still names the origin, and a refusal says the
  # mirror carried the ask without printing the base, which may hold credentials.
  if [ -n "${RUNTIME_MIRROR_BASE:-}" ]; then
    url="${RUNTIME_MIRROR_BASE%/}/${url#*://}"
    via=" via RUNTIME_MIRROR_BASE"
  fi
  # What a cut transfer fetched is kept under its digest, and the next try or run goes on from it.
  # Each fetch takes the kept bytes by rename and writes a file of its own, so two never write one;
  # a file a killed fetch left is taken once its process is gone. Only a digest names one.
  local kept= work=$3 left rc try
  if runtime_archive_cache_name "$2"; then
    kept=${cache:-${XDG_CACHE_HOME:-${HOME:-/var/tmp}/.cache}/2mw2lt}
    [ -n "$cache" ] || prune_runtime_archive_cache "$kept"
    if mkdir -p "$kept" 2>/dev/null; then
      kept=$kept/.partial.$2
      work=$kept.$$
      for left in "$kept" "$kept".*; do
        [ -f "$left" ] || continue
        [ "$left" = "$kept" ] || ! ps -p "${left##*.}" >/dev/null 2>&1 || continue
        mv "$left" "$work" 2>/dev/null && break
      done
    else
      kept=
    fi
  fi
  # The tries are this loop's, each going on from what the last one left (curl's own --retry may
  # start over), and an HTTP/2 stream error (curl 92) is tried again like any other, the one
  # transient a runner's route to a pinned tarball keeps throwing (#5974's class, measured
  # 2026-10-16). A connection that stalls once open is ended by the speed floor, so it cannot hold
  # the tools lock.
  for try in 1 2 3 4; do
    rc=0
    curl -fsSL -C - --speed-time 60 --speed-limit 1024 -o "$work" "$url" || rc=$?
    [ "$rc" != 0 ] || break
    # 33 and 36: the server will not go on from what is held, so it is asked for the whole.
    case $rc in 33|36) rm -f "$work" ;; esac
    [ "$try" = 4 ] || sleep "$try"
  done
  if [ "$rc" != 0 ]; then
    echo "runtime: $1 not fetched: curl exited $rc$via" >&2
    if [ -n "$kept" ] && [ -s "$work" ]; then mv "$work" "$kept"; else rm -f "$work"; fi
    exit 1
  fi
  [ "$work" = "$3" ] || mv "$work" "$3" || exit 1
  sha_ok "$2" "$3" || { echo "runtime: $1 does not match its pinned digest$via" >&2; rm -f "$3"; exit 1; }
  if [ -n "$cache" ] && mkdir -p "$cache" 2>/dev/null; then
    if temp=$(mktemp "$cache/.fetch.XXXXXX" 2>/dev/null); then
      if cat "$3" > "$temp" && chmod 0644 "$temp" && mv "$temp" "$cached"; then
        :
      else
        rm -f "$temp"
        echo "runtime: archive cache $cache could not be filled" >&2
      fi
    else
      echo "runtime: archive cache $cache could not be filled" >&2
    fi
    prune_runtime_archive_cache "$cache"
  fi
}

runtime_archive_cache_name() {  # a lowercase sha256, the only cache entry name fetch trusts
  [ "${#1}" -eq 64 ] && [ -z "${1//[0-9a-f]/}" ]
}

prune_runtime_archive_cache() {  # <cache directory>: entries unread for 30 days, best effort
  [ -n "$1" ] && [ -d "$1" ] || return 0
  local file name
  while IFS= read -r -d '' file; do
    name=${file##*/}
    case $name in
      .fetch.*|.partial.*) ;;
      *) runtime_archive_cache_name "$name" || continue ;;
    esac
    rm -f "$file" 2>/dev/null || true
  done < <(find "$1" -type f -mtime +29 -print0 2>/dev/null)
}

sha_ok() {  # <sha256> <file>
  if command -v sha256sum >/dev/null 2>&1; then
    printf '%s  %s\n' "$1" "$2" | sha256sum -c --quiet - >/dev/null 2>&1
  else
    local actual
    actual=$(shasum -a 256 "$2")
    [ "${actual%% *}" = "$1" ]
  fi
}

NODE_VERSION=26.8.1
NODE_LINUX_X64_SHA256=3e301118d7df53d563b7e96c1617545f26e2f76f9724be668d6cab65c15dda5d
NODE_LINUX_ARM64_SHA256=23c1b4d19e2f12a7d06fe8aa3d6e0e4923cf77a47e13c5ccdf32fadaa33960f2
NODE_DARWIN_ARM64_SHA256=6e577fd0d9db776db82306629e441a9dace416702622aebdd171c9dfaa41f4d2
# ZCode's own Node, an LTS line apart from NODE_VERSION: zcode-app-cli extracts a GitHub plugin
# source with its bundled yauzl 2, whose entry reads stall on Node 26 partway through an archive, so
# a marketplace add from GitHub never returns there (measured 2026-12-08; Node 24 adds it in seconds).
ZCODE_NODE_VERSION=24.23.0
ZCODE_NODE_LINUX_X64_SHA256=2fc22187ff0f84142061112bb34fa8e1f5161172f0735b8aa98ba45917fa2369
ZCODE_NODE_LINUX_ARM64_SHA256=2887a787e600588c0bac69748f8544b5627aff1e6957634225e6f59940297d7b
ZCODE_NODE_DARWIN_ARM64_SHA256=fceeebf57c1f4f18aa6aa92114e60e3a55fa8a31210fffac52a2886b24a957c6
UV_VERSION=0.12.9
UV_LINUX_X64_SHA256=ec7a99cd05e0cd7f80243f135ce1361c76835cb0ee60055d14d20eba8eba1460
UV_LINUX_ARM64_SHA256=c36fe17937ff6bd16dc42fc13854b5465999fcab2efe0af559381e945e3c6001
UV_DARWIN_ARM64_SHA256=301f72afaf54060f92da7016cb0115bd077f43a9c8e39c1d8170a0bac80fd398

# The Temurin JDK macOS workers and CI runners run Gradle with. The service user's agent carries it
# beside Go and PostgreSQL; machine/internal/gateenv.JDKVersion holds the same pin.
JDK_VERSION=25.0.4.1+1
JDK_DARWIN_ARM64_SHA256=61979887f7506a24a57439ff99adb8b3a7fc89977d9cfe3b8984f58a981b7b9d

jdk_pinned_here() {
  [ "$(uname -s):$(uname -m)" = Darwin:arm64 ]
}

install_jdk() {  # <prefix>; the JDK lands at <prefix>/Contents/Home, checked before it is used
  local prefix=$1 java="$1/Contents/Home/bin/java" stage url file
  jdk_pinned_here || { echo "runtime: no pinned JDK for $(uname -s)/$(uname -m)" >&2; return 1; }
  [ -x "$java" ] && "$java" -version >/dev/null 2>&1 && return
  url=${JDK_VERSION/+/%2B}
  file=${JDK_VERSION/+/_}
  mkdir -p "$(dirname "$prefix")" || return
  stage=$(mktemp -d "$prefix.XXXXXX") || return
  ( fetch "https://github.com/adoptium/temurin25-binaries/releases/download/jdk-$url/OpenJDK25U-jdk_aarch64_mac_hotspot_$file.tar.gz" \
    "$JDK_DARWIN_ARM64_SHA256" "$TMP/jdk.tar.gz" ) || { rm -rf "$stage"; return 1; }
  tar -xzf "$TMP/jdk.tar.gz" -C "$stage" --strip-components 1 || { rm -rf "$stage"; return 1; }
  if ! "$stage/Contents/Home/bin/java" -version >/dev/null 2>&1; then
    rm -rf "$stage"
    echo "runtime: the JDK does not run after install" >&2
    return 1
  fi
  rm -rf "$prefix" && mv "$stage" "$prefix"
}

select_runtime_archives() {
  case "$(uname -s):$(uname -m)" in
    Linux:x86_64)
      NODE_URL="https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-linux-x64.tar.xz"
      NODE_SHA256=$NODE_LINUX_X64_SHA256
      ZCODE_NODE_URL="https://nodejs.org/dist/v$ZCODE_NODE_VERSION/node-v$ZCODE_NODE_VERSION-linux-x64.tar.xz"
      ZCODE_NODE_SHA256=$ZCODE_NODE_LINUX_X64_SHA256
      NODE_TAR_FLAG=-xJf
      UV_ARCHIVE=uv-x86_64-unknown-linux-gnu
      UV_SHA256=$UV_LINUX_X64_SHA256
      ;;
    Linux:aarch64)
      NODE_URL="https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-linux-arm64.tar.xz"
      NODE_SHA256=$NODE_LINUX_ARM64_SHA256
      ZCODE_NODE_URL="https://nodejs.org/dist/v$ZCODE_NODE_VERSION/node-v$ZCODE_NODE_VERSION-linux-arm64.tar.xz"
      ZCODE_NODE_SHA256=$ZCODE_NODE_LINUX_ARM64_SHA256
      NODE_TAR_FLAG=-xJf
      UV_ARCHIVE=uv-aarch64-unknown-linux-gnu
      UV_SHA256=$UV_LINUX_ARM64_SHA256
      ;;
    Darwin:arm64)
      NODE_URL="https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-darwin-arm64.tar.gz"
      NODE_SHA256=$NODE_DARWIN_ARM64_SHA256
      ZCODE_NODE_URL="https://nodejs.org/dist/v$ZCODE_NODE_VERSION/node-v$ZCODE_NODE_VERSION-darwin-arm64.tar.gz"
      ZCODE_NODE_SHA256=$ZCODE_NODE_DARWIN_ARM64_SHA256
      NODE_TAR_FLAG=-xzf
      UV_ARCHIVE=uv-aarch64-apple-darwin
      UV_SHA256=$UV_DARWIN_ARM64_SHA256
      ;;
    *)
      echo "runtime: unsupported platform $(uname -s)/$(uname -m)" >&2
      return 1
      ;;
  esac
}

install_node() {  # [prefix]
  local prefix=${1:-/opt/node}
  local versioned="$prefix-v$NODE_VERSION"
  select_runtime_archives || return
  if [ "$("$prefix/bin/node" --version 2>/dev/null)" != "v$NODE_VERSION" ]; then
    # Each step's failure is returned, since a caller's || turns errexit off: a tree that did not
    # unpack whole is never linked, and is removed so the next run installs again.
    fetch "$NODE_URL" "$NODE_SHA256" "$TMP/node.tar" || return
    mkdir -p "$(dirname "$prefix")" || return
    rm -rf "$versioned" && mkdir -p "$versioned" || return
    tar "$NODE_TAR_FLAG" "$TMP/node.tar" -C "$versioned" --strip-components=1 || { rm -rf "$versioned"; return 1; }
    ln -sfn "$versioned" "$prefix"
  fi
}

# ZCode's CLI (#7629): one self-contained tree per pin — its own Node, the package and its four
# dependencies at the integrity steering/host/zcode/package-lock.json pins, and bin/zcode, which runs
# that Node, so neither a PATH node nor a person's own global zcode is ever what the agent runs. The
# pin is zcode.PinnedVersion's twin; machine/internal/zcode's test holds the two together.
ZCODE_VERSION=4.2.1-56

install_zcode() {  # <prefix> <dir holding package.json and package-lock.json>
  local prefix=$1 lock=$2 stage
  [ "$("$prefix/bin/zcode" --version 2>/dev/null | sed -n 1p)" = "zcode-app-cli $ZCODE_VERSION" ] &&
    [ "$("$prefix/node/bin/node" --version 2>/dev/null)" = "v$ZCODE_NODE_VERSION" ] && return
  select_runtime_archives || return
  mkdir -p "$(dirname "$prefix")"
  stage=$(mktemp -d "$prefix.XXXXXX")
  fetch "$ZCODE_NODE_URL" "$ZCODE_NODE_SHA256" "$TMP/zcode-node.tar"
  mkdir -p "$stage/node" "$stage/bin"
  tar "$NODE_TAR_FLAG" "$TMP/zcode-node.tar" -C "$stage/node" --strip-components=1
  cp "$lock/package.json" "$lock/package-lock.json" "$stage/"
  (cd "$stage" && PATH="$stage/node/bin:$PATH" npm ci --no-audit --no-fund --loglevel=error)
  printf '#!/bin/sh\nexec "%s/node/bin/node" "%s/node_modules/zcode-app-cli/bin/zcode.js" "$@"\n' "$prefix" "$prefix" > "$stage/bin/zcode"
  chmod 755 "$stage/bin/zcode"
  # Only a tree whose CLI answers the pin is put in place: a failed fetch or install leaves the
  # prefix as it was, never half a tree the resolver would take.
  if [ "$("$stage/node/bin/node" "$stage/node_modules/zcode-app-cli/bin/zcode.js" --version 2>/dev/null | sed -n 1p)" != "zcode-app-cli $ZCODE_VERSION" ]; then
    rm -rf "$stage"
    echo "runtime: zcode-app-cli $ZCODE_VERSION did not answer its pin after install" >&2
    return 1
  fi
  rm -rf "$prefix" && mv "$stage" "$prefix"
}

# The OpenCode a worker and a judge run: @opencode/cli's platform binary, at the digest of the npm
# tarball that carries it, so a person's own opencode on PATH is never what either runs. The pin is
# machine/internal/opencode/install.PinnedVersion's twin, and its test holds the two together.
OPENCODE_VERSION=2.6.7
OPENCODE_LINUX_X64_SHA256=fdde270813c51927d3b1344f91465c253b92141c476639b72048be7a4448a1ab
OPENCODE_DARWIN_ARM64_SHA256=bf2b1383856fdc248da80b46602680db66fd9f6dc65dc72b74f397792b5daddd

install_opencode() {  # <prefix>
  local prefix=$1 platform digest stage left
  # A Linux restart SIGKILLs this detached build with the agent's cgroup (KillMode=mixed), which no
  # trap sees, so the next build, under the same tools lock, removes and names the stage it left.
  for left in "$prefix".??????; do
    [ -d "$left" ] || continue
    rm -rf "$left"
    echo "runtime: removed $left, left by an @opencode/cli $OPENCODE_VERSION install killed before it finished" >&2
  done
  [ "$("$prefix/bin/opencode" --version 2>/dev/null | sed -n 1p)" = "opencode v$OPENCODE_VERSION" ] && return
  case "$(uname -s):$(uname -m)" in
    Linux:x86_64) platform=linux-x64 digest=$OPENCODE_LINUX_X64_SHA256 ;;
    Darwin:arm64) platform=darwin-arm64 digest=$OPENCODE_DARWIN_ARM64_SHA256 ;;
    # No worker runs OpenCode on a host the pin has no binary for; its tools step goes on.
    *) echo "runtime: no pinned OpenCode for $(uname -s)/$(uname -m); a worker here cannot run one" >&2; return 0 ;;
  esac
  mkdir -p "$(dirname "$prefix")"
  stage=$(mktemp -d "$prefix.XXXXXX")
  # A failed fetch, unpack or pin removes the stage and names the step, and a TERM, INT or HUP during
  # any of them removes it and says so (#10887). Bash runs a trap only between
  # commands, so each step runs in the background under a `wait` the trap interrupts, and the trap
  # stops the step it interrupted. The handler's first act is to ignore the signals, for a step that
  # signals again would re-enter it, nested without bound (#13564).
  trap 'trap "" TERM INT HUP; opencode_stop "$stage"' TERM INT HUP
  if ! opencode_step fetch "https://registry.npmjs.org/@opencode/cli-$platform/-/cli-$platform-$OPENCODE_VERSION.tgz" "$digest" "$TMP/opencode.tgz"; then
    opencode_abandon "$stage" "its tarball was not fetched"
    return 1
  fi
  if ! opencode_step tar -xzf "$TMP/opencode.tgz" -C "$stage" --strip-components=1 package/bin/opencode; then
    opencode_abandon "$stage" "its tarball did not unpack"
    return 1
  fi
  # As install_zcode: only a binary that answers its pin is put in place.
  # The redirects are the step's own, so a signal's line from the trap still reaches stderr.
  : > "$TMP/opencode.version"
  opencode_step sh -c 'exec "$0" --version >"$1" 2>/dev/null' "$stage/bin/opencode" "$TMP/opencode.version" || true
  if [ "$(sed -n 1p "$TMP/opencode.version")" != "opencode v$OPENCODE_VERSION" ]; then
    opencode_abandon "$stage" "it did not answer its pin after install"
    return 1
  fi
  trap - TERM INT HUP
  rm -rf "$prefix" && mv "$stage" "$prefix"
}

opencode_step() {  # <command...>; fetch's exit ends only its own background subshell
  local rc=0
  OPENCODE_STEP=
  # A trap can run between the `&` and the assignment after it, with the step launched but not yet
  # recorded (#11096): the pending mark tells the handler to take it from `$!`, unless `$!` is still
  # the job before it, the trap having come before the `&`.
  OPENCODE_BEFORE=$(opencode_lastjob)
  OPENCODE_PENDING=1
  "$@" &
  OPENCODE_STEP=$!
  OPENCODE_PENDING=
  wait "$OPENCODE_STEP" || rc=$?
  OPENCODE_STEP=
  return "$rc"
}

# The last background job's pid, "" before any. macOS's /bin/bash 3.2, which runs the tools step,
# refuses every expansion of `$!` under `set -u` until a job has started, ${!:-} included, so it is
# read with -u off in a command substitution's own shell.
opencode_lastjob() { set +u; printf '%s' "$!"; }

opencode_stop() {  # <stage>
  # The caller runs under `set -eu`, and each of these fails on an ordinary way through (no child
  # left, the step already gone, wait's own 143), so none may end the handler before the rm.
  local step=${OPENCODE_STEP:-} last
  last=$(opencode_lastjob)
  if [ -z "$step" ] && [ -n "${OPENCODE_PENDING:-}" ] && [ -n "$last" ] && [ "$last" != "${OPENCODE_BEFORE:-}" ]; then
    step=$last
  fi
  if [ -n "$step" ]; then
    pkill -TERM -P "$step" 2>/dev/null || true
    kill -TERM "$step" 2>/dev/null || true
    # A wait a signal cut short is taken again until the step is gone: 127 is a step not ours to wait for.
    local rc=0
    while kill -0 "$step" 2>/dev/null && [ "$rc" != 127 ]; do
      rc=0
      wait "$step" 2>/dev/null || rc=$?
    done
  fi
  rm -rf "$1"
  echo "runtime: @opencode/cli $OPENCODE_VERSION install stopped by a signal; its stage is removed" >&2
  exit 143
}

opencode_abandon() {  # <stage> <why>
  trap - TERM INT HUP
  rm -rf "$1"
  echo "runtime: @opencode/cli $OPENCODE_VERSION not installed: $2" >&2
}

# The Devin CLI a review's judge runs (#9781): the release tarball Cognition publishes for the
# version, at the digest both its manifest and Homebrew's devin-cli cask name. Neither the cask nor
# cli.devin.ai's install script takes a version (the script's pin is baked in at build time, and it
# ends in an interactive `devin setup`), so the tarball is fetched by its digest instead. The pin is
# machine/internal/devin/install.PinnedVersion's twin, and its test holds the two together.
DEVIN_VERSION=3000.18.13
DEVIN_LINUX_X64_SHA256=1edcb419fd3b1327624c2458d7d08db653a7619a6b57831076a7fe6c89f3589d
DEVIN_DARWIN_ARM64_SHA256=c917e3f7e070fa4166ef56caef1797e8298e40003c747079a639c97dbb26440a

install_devin() {  # <prefix>
  local prefix=$1 target digest stage
  [ "$("$prefix/bin/devin" --version 2>/dev/null | sed -n 1p | cut -d' ' -f1-2)" = "devin $DEVIN_VERSION" ] && return
  case "$(uname -s):$(uname -m)" in
    Linux:x86_64) target=x86_64-unknown-linux digest=$DEVIN_LINUX_X64_SHA256 ;;
    Darwin:arm64) target=aarch64-apple-darwin digest=$DEVIN_DARWIN_ARM64_SHA256 ;;
    # No judge runs Devin on a host the pin has no binary for; its tools step goes on.
    *) echo "runtime: no pinned Devin CLI for $(uname -s)/$(uname -m); a judge here cannot run one" >&2; return 0 ;;
  esac
  mkdir -p "$(dirname "$prefix")"
  stage=$(mktemp -d "$prefix.XXXXXX")
  fetch "https://static.devin.ai/cli/$DEVIN_VERSION/devin-$DEVIN_VERSION-$target.tar.gz" "$digest" "$TMP/devin.tar.gz"
  tar -xzf "$TMP/devin.tar.gz" -C "$stage"
  # As install_zcode: only a binary that answers its pin is put in place.
  if [ "$("$stage/bin/devin" --version 2>/dev/null | sed -n 1p | cut -d' ' -f1-2)" != "devin $DEVIN_VERSION" ]; then
    rm -rf "$stage"
    echo "runtime: the Devin CLI $DEVIN_VERSION did not answer its pin after install" >&2
    return 1
  fi
  rm -rf "$prefix" && mv "$stage" "$prefix"
}

# The Antigravity CLI a judge runs, built directly from its public standalone archive at the
# digest its release serves. As install_devin, machine/internal/agy/install.PinnedVersion holds the
# same version pin.
AGY_VERSION=1.6.1
AGY_BUILD=1.6.1-5833254750781440
AGY_LINUX_X64_SHA256=773d7e6bdcd48d5d522e09ffa100b56d3247a95d570f41ad72fe4ce4dd2f963b
AGY_DARWIN_ARM64_SHA256=9308bbf606a651a87bce3aa554c29aad4f4e3f7cec3af0c1b1099a7446dfccaf

install_agy() {  # <prefix>
  local prefix=$1 target archive digest stage
  [ "$("$prefix/bin/agy" --version 2>/dev/null | sed -n 1p)" = "$AGY_VERSION" ] && return
  case "$(uname -s):$(uname -m)" in
    Linux:x86_64) target=linux-x64 archive=cli_linux_x64.tar.gz digest=$AGY_LINUX_X64_SHA256 ;;
    Darwin:arm64) target=darwin-arm archive=cli_mac_arm64.tar.gz digest=$AGY_DARWIN_ARM64_SHA256 ;;
    *) echo "runtime: no pinned Antigravity CLI for $(uname -s)/$(uname -m); a judge here cannot run one" >&2; return 0 ;;
  esac
  mkdir -p "$(dirname "$prefix")"
  stage=$(mktemp -d "$prefix.XXXXXX")
  fetch "https://storage.googleapis.com/antigravity-public/antigravity-cli/$AGY_BUILD/$target/$archive" "$digest" "$TMP/agy.tar.gz"
  mkdir -p "$stage/bin"
  tar -xzf "$TMP/agy.tar.gz" -C "$stage/bin"
  if [ -x "$stage/bin/antigravity" ] && [ ! -e "$stage/bin/agy" ]; then
    mv "$stage/bin/antigravity" "$stage/bin/agy"
  fi
  chmod 755 "$stage/bin/agy"
  if [ "$("$stage/bin/agy" --version 2>/dev/null | sed -n 1p)" != "$AGY_VERSION" ]; then
    rm -rf "$stage"
    echo "runtime: the Antigravity CLI $AGY_VERSION did not answer its pin after install" >&2
    return 1
  fi
  rm -rf "$prefix" && mv "$stage" "$prefix"
}

install_uv() {  # [bin_dir]
  local bin_dir=${1:-/usr/local/bin}
  select_runtime_archives || return
  # `uv --version` names its target after the version: `uv 0.12.9 (x86_64-unknown-linux-gnu)`.
  local host=${UV_HOST_DIR:-/usr/local/bin}
  case "$("$bin_dir/uv" --version 2>/dev/null)" in "uv $UV_VERSION "*) ;; *)
    # As install_go: the host's own install-runtime.sh copy, when it is the pinned build for
    # this target, spares a fetch that some runner hosts cannot make.
    if [ "$host" != "$bin_dir" ] && [ "$("$host/uv" --version 2>/dev/null)" = "uv $UV_VERSION (${UV_ARCHIVE#uv-})" ] &&
      [ -x "$host/uvx" ]; then
      mkdir -p "$bin_dir" && install -m 755 "$host/uv" "$host/uvx" "$bin_dir/" && return
    fi
    fetch "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/$UV_ARCHIVE.tar.gz" "$UV_SHA256" "$TMP/uv.tar.gz"
    tar -xzf "$TMP/uv.tar.gz" -C "$TMP"
    mkdir -p "$bin_dir"
    install -m 755 "$TMP/$UV_ARCHIVE/uv" "$TMP/$UV_ARCHIVE/uvx" "$bin_dir/" ;;
  esac
}

# Go and PostgreSQL for the coordination/ guards (#3706): one pinned build for the mini, the
# hosted lane and a reviewer's host. coordination/internal/pgtest verifies what this records.
GO_VERSION=1.27.5
GO_LINUX_X64_SHA256=174b28eaedab04ef98bf14ee72d24122d14f66fcde618c76028b61d9f88fff91
GO_LINUX_ARM64_SHA256=6646f0fca41f88090aef3ebbfc2b93a80b33c329f16f8a140302809eea0ebbdb
GO_DARWIN_ARM64_SHA256=fc3e42ad253316ca380b8c79650e5949a2070035240bcba14020400eef19d2b0
PG_VERSION=18.6
PG_SHA256=555610c24d53e4316da5b7d3fc25c279d96856d5e0e23ee308c328c5fa881d9f

# Asked with GOTOOLCHAIN=local and none of the host's own Go configuration, which can make an
# installed Go look for another toolchain, or fail, before it answers.
go_says() (  # <go>: its `version` line
  go=$1
  for v in "${!GO@}"; do unset "$v"; done
  GOTOOLCHAIN=local GOENV=off "$go" version 2>/dev/null
)

install_go() {  # <prefix>; the toolchain lands at <prefix>/bin/go, go<version> linked beside it
  local prefix=$1 arch sha said
  case "$(uname -s):$(uname -m)" in
    Linux:x86_64) arch=linux-amd64 sha=$GO_LINUX_X64_SHA256 ;;
    Linux:aarch64) arch=linux-arm64 sha=$GO_LINUX_ARM64_SHA256 ;;
    Darwin:arm64) arch=darwin-arm64 sha=$GO_DARWIN_ARM64_SHA256 ;;
    *) echo "runtime: no pinned Go for $(uname -s)/$(uname -m)" >&2; return 1 ;;
  esac
  said="go version go$GO_VERSION ${arch/-//}"
  if [ "$(go_says "$prefix/bin/go")" != "$said" ]; then
    # A host whose install-runtime.sh already put the pinned toolchain at /opt offers it, checked by
    # its version: from some runner hosts go.dev is unreachable and its mirror crawls.
    local host=${GO_HOST_PREFIX:-/opt/go-$GO_VERSION}
    if [ "$host" != "$prefix" ] && [ "$(go_says "$host/bin/go")" = "$said" ]; then
      rm -rf "$prefix.part" && mkdir -p "$(dirname "$prefix")" && cp -R "$host" "$prefix.part" &&
        rm -rf "$prefix" && mv "$prefix.part" "$prefix"
    else
      fetch "https://go.dev/dl/go$GO_VERSION.$arch.tar.gz" "$sha" "$TMP/go.tgz"
      rm -rf "$TMP/go" && tar xzf "$TMP/go.tgz" -C "$TMP"
      rm -rf "$prefix" && mkdir -p "$(dirname "$prefix")" && mv "$TMP/go" "$prefix"
    fi
  fi
  # go<version> beside go: GOTOOLCHAIN=go<version>+path then runs this toolchain wherever a login
  # shell's PATH has left its bin (#11357). Made at install, since a session a person opened by hand
  # has no launch to make it, and again beside an install that already stands.
  ln -sfn go "$prefix/bin/go$GO_VERSION"
}

# Caddy, the one edge (go-full-rework-design.md §4): the gateway's and the local Go runner's. The
# release publishes SHA-512s; these are the SHA-256s of the tarballs that matched their own.
CADDY_VERSION=2.11.4
CADDY_LINUX_X64_SHA256=527fbf917c39189a1e3b31d34fa955601680b2d5c8055d2a87b8b9588dec7bb9
CADDY_LINUX_ARM64_SHA256=52d42ae12b3462097e9868da6dfed3c9648ae12edd3b3638102312af84cb6904
CADDY_DARWIN_ARM64_SHA256=9efb0af2d6cf09cfb5053c0e51721b9b3d4956d346234f39368d943d25a3c9a7

install_caddy() {  # <bin_dir>; caddy lands at <bin_dir>/caddy
  local dir=$1 arch sha
  case "$(uname -s):$(uname -m)" in
    Linux:x86_64) arch=linux_amd64 sha=$CADDY_LINUX_X64_SHA256 ;;
    Linux:aarch64) arch=linux_arm64 sha=$CADDY_LINUX_ARM64_SHA256 ;;
    Darwin:arm64) arch=mac_arm64 sha=$CADDY_DARWIN_ARM64_SHA256 ;;
    *) echo "runtime: no pinned Caddy for $(uname -s)/$(uname -m)" >&2; return 1 ;;
  esac
  case "$("$dir/caddy" version 2>/dev/null)" in "v$CADDY_VERSION" | "v$CADDY_VERSION "*) return ;; esac
  fetch "https://github.com/caddyserver/caddy/releases/download/v$CADDY_VERSION/caddy_${CADDY_VERSION}_$arch.tar.gz" "$sha" "$TMP/caddy.tar.gz"
  tar -xzf "$TMP/caddy.tar.gz" -C "$TMP" caddy
  mkdir -p "$dir" && install -m 755 "$TMP/caddy" "$dir/caddy"
}

# gh, for the packer on the orchestrator: it shows a release's Mac agents were attested by release.yml
# (steering/host/pack-agent-release.sh). The kit's own copy under SESSION_TOOLS serves sessions, not this.
install_gh() {  # <bin_dir>; gh lands at <bin_dir>/gh
  local dir=$1 arch sha
  case "$(uname -s):$(uname -m)" in
    Linux:x86_64) arch=linux_amd64 sha=$GH_LINUX_AMD64_SHA256 ;;
    Linux:aarch64) arch=linux_arm64 sha=$GH_LINUX_ARM64_SHA256 ;;
    *) echo "runtime: no pinned gh for $(uname -s)/$(uname -m)" >&2; return 1 ;;
  esac
  [ "$("$dir/gh" --version 2>/dev/null | sed -n 1p | cut -d' ' -f1-3)" = "gh version $GH_VERSION" ] && return
  fetch "https://github.com/cli/cli/releases/download/v$GH_VERSION/gh_${GH_VERSION}_$arch.tar.gz" "$sha" "$TMP/gh.tar.gz"
  rm -rf "$TMP/gh" && mkdir -p "$TMP/gh" && tar -xzf "$TMP/gh.tar.gz" -C "$TMP/gh" "gh_${GH_VERSION}_$arch/bin/gh"
  mkdir -p "$dir" && install -m 755 "$TMP/gh/gh_${GH_VERSION}_$arch/bin/gh" "$dir/gh"
}

pg_bin_match() {  # <bin dir>
  for t in postgres initdb pg_ctl psql createdb; do
    [ "$("$1/$t" --version 2>/dev/null)" = "$t (PostgreSQL) $PG_VERSION" ] || return 1
  done
}

pg_tools_match() {  # <prefix>
  pg_bin_match "$1/bin"
}

# The Go and PostgreSQL a build, rehearsal or restore runs: the pin, found by its version and never
# taken as PATH's default (#12400). A caller's GO or COORDINATION_PG_BIN is the only place asked.
# Otherwise the agent kit's (agent-tools.sh, a Mac) and the host's own under /opt (install-runtime.sh,
# provision-coordination.sh); and for Go any copy on PATH answering the pin, as a CI runner holds it.
pinned_go() {  # prints the go binary
  local c looked=""
  if [ -n "${GO:-}" ]; then set -- "$GO"
  else
    set -- "${HOME:-}/.local/share/2mw2lt-agent/tools/go-$GO_VERSION/bin/go" "${GO_HOST_PREFIX:-/opt/go-$GO_VERSION}/bin/go"
    while IFS= read -r c; do set -- "$@" "$c"; done < <(type -aP go)
  fi
  for c; do
    case "$(go_says "$c")" in "go version go$GO_VERSION "*) printf '%s\n' "$c"; return 0 ;; esac
    looked="$looked $c"
  done
  echo "runtime: Go $GO_VERSION is needed and none of these is it:$looked" >&2
  return 1
}

pinned_pg_bin() {  # prints the bin directory
  local d looked=""
  if [ -n "${COORDINATION_PG_BIN:-}" ]; then set -- "$COORDINATION_PG_BIN"
  else
    set -- ${COORDINATION_PG_PREFIX:+"$COORDINATION_PG_PREFIX/bin"} \
      "${HOME:-}/.local/share/2mw2lt-agent/tools/postgresql-$PG_VERSION/bin" \
      /opt/2mw2lt-pg/bin "${PG_HOST_PREFIX:-/opt/postgresql-$PG_VERSION}/bin"
  fi
  for d; do
    if pg_bin_match "$d"; then printf '%s\n' "$d"; return 0; fi
    looked="$looked $d"
  done
  echo "runtime: PostgreSQL $PG_VERSION is needed and none of these holds it:$looked" >&2
  return 1
}

# pg_stat_statements is the one contrib module built, for per-statement timing in production.
pg_contrib_ready() {  # <prefix>
  [ -f "$("$1/bin/pg_config" --sharedir 2>/dev/null)/extension/pg_stat_statements.control" ]
}

pg_pinned() {  # <prefix>: the pinned build, from the checked source, with its contrib module
  pg_tools_match "$1" && grep -qx "sha256=$PG_SHA256" "$1/build-provenance.txt" 2>/dev/null \
    && grep -qx "contrib=pg_stat_statements" "$1/build-provenance.txt" && pg_contrib_ready "$1"
}

install_postgres_dependencies() {
  { command -v cc && command -v make && command -v bzip2 && command -v bison && command -v flex \
    && perl -MFindBin -e 1 && [ -e /usr/include/zlib.h ]; } >/dev/null 2>&1 \
    || { apt-get update -q && apt-get install -yq gcc make libc6-dev zlib1g-dev bzip2 bison flex perl >/dev/null; }
}

install_postgres() {  # <prefix>; built from the checked source, with build-provenance.txt beside it
  local prefix=$1 url="https://ftp.postgresql.org/pub/source/v$PG_VERSION/postgresql-$PG_VERSION.tar.bz2" sdk=""
  pg_pinned "$prefix" && return
  # As install_go: a host's own pinned build at /opt is copied, since the build is relocatable. A
  # new runner on a host with a slow uplink otherwise spent most of a chunk fetching the source.
  local host=${PG_HOST_PREFIX:-/opt/postgresql-$PG_VERSION}
  if [ "$host" != "$prefix" ] && pg_pinned "$host"; then
    rm -rf "$prefix.part" && mkdir -p "$(dirname "$prefix")" && cp -R "$host" "$prefix.part" &&
      rm -rf "$prefix" && mv "$prefix.part" "$prefix" && pg_pinned "$prefix" && return
  fi
  if [ "$(uname -s)" = Darwin ]; then
    kit_developer_tools postgresql xcrun make cc || return 1
    sdk=$(xcrun --show-sdk-path)
    [ -d "$sdk" ] || { echo "runtime: an Apple SDK is required" >&2; return 1; }
  fi
  [[ $(make --version) == "GNU Make "* ]] || { echo "runtime: GNU make is required" >&2; return 1; }
  fetch "$url" "$PG_SHA256" "$TMP/pg.tar.bz2"
  rm -rf "$TMP/postgresql-$PG_VERSION"
  tar xjf "$TMP/pg.tar.bz2" -C "$TMP"
  ( cd "$TMP/postgresql-$PG_VERSION" \
    && PG_SYSROOT="$sdk" ./configure --prefix="$prefix" --without-icu --without-readline >/dev/null \
    && make -j8 >/dev/null && make install >/dev/null \
    && make -C contrib/pg_stat_statements install >/dev/null ) || return
  pg_tools_match "$prefix" || { echo "runtime: PostgreSQL fixture tools did not read back" >&2; return 1; }
  { printf 'source=%s\nsha256=%s\n' "$url" "$PG_SHA256"
    [ -z "$sdk" ] || printf 'sdk=%s\n' "$sdk"
    printf 'configure=--without-icu --without-readline\ncontrib=pg_stat_statements\ncompiler=%s\n' "$(cc --version | sed -n '1p')"
    for t in postgres initdb pg_ctl psql createdb; do
      if command -v sha256sum >/dev/null 2>&1; then sum=$(sha256sum "$prefix/bin/$t"); else sum=$(shasum -a 256 "$prefix/bin/$t"); fi
      printf 'binary_%s_sha256=%s\n' "$t" "${sum%% *}"
    done; } > "$prefix/build-provenance.txt"
}

# The state backup's tools (doc 139) on a Mac, so its guard runs there rather than reporting NOT RUN:
# zstd built from the checked source, the rest the vendors' darwin releases, each against a digest
# the vendor's release records. backup-tools.sh installs the Linux builds from the same versions.
RCLONE_VERSION=1.75.1
AGE_VERSION=1.3.2
ZSTD_VERSION=1.5.7
RCLONE_DARWIN_ARM64_SHA256=c61d7a371c62bcbbe882c3423aa4b8bf63485c248dd0f692997b8f0c3f6d0c6f
AGE_DARWIN_ARM64_SHA256=e2020b073c44f692685a24d6abc378817eb81ffaaf49fd0531ef8565f767f2f5
ZSTD_SHA256=eb33e51f49a15e023950cd7825ca74a4a2b43db8354825ac24fc1b7ee09e6fa3

install_backup_tools() {  # <bin_dir>; zstd, age, age-keygen and rclone land in <bin_dir>
  local dir=$1
  [ "$(uname -s):$(uname -m)" = Darwin:arm64 ] || { echo "runtime: no pinned backup tools for $(uname -s)/$(uname -m)" >&2; return 1; }
  mkdir -p "$dir"
  case "$("$dir/zstd" --version 2>/dev/null)" in *" v$ZSTD_VERSION,"*) ;; *)
    fetch "https://github.com/facebook/zstd/releases/download/v$ZSTD_VERSION/zstd-$ZSTD_VERSION.tar.gz" "$ZSTD_SHA256" "$TMP/zstd.tar.gz"
    rm -rf "$TMP/zstd-$ZSTD_VERSION" && tar -xzf "$TMP/zstd.tar.gz" -C "$TMP"
    ( cd "$TMP/zstd-$ZSTD_VERSION" && make -j8 -s zstd >/dev/null ) && install -m 755 "$TMP/zstd-$ZSTD_VERSION/programs/zstd" "$dir/zstd" \
      || { echo "runtime: zstd did not build" >&2; return 1; } ;;
  esac
  if [ "$("$dir/age" --version 2>/dev/null)" != "v$AGE_VERSION" ] || [ "$("$dir/age-keygen" --version 2>/dev/null)" != "v$AGE_VERSION" ]; then
    fetch "https://github.com/FiloSottile/age/releases/download/v$AGE_VERSION/age-v$AGE_VERSION-darwin-arm64.tar.gz" "$AGE_DARWIN_ARM64_SHA256" "$TMP/age.tar.gz"
    tar -xzf "$TMP/age.tar.gz" -C "$TMP" age/age age/age-keygen
    install -m 755 "$TMP/age/age" "$TMP/age/age-keygen" "$dir/"
  fi
  if [ "$("$dir/rclone" version 2>/dev/null | head -1)" != "rclone v$RCLONE_VERSION" ]; then
    fetch "https://downloads.rclone.org/v$RCLONE_VERSION/rclone-v$RCLONE_VERSION-osx-arm64.zip" "$RCLONE_DARWIN_ARM64_SHA256" "$TMP/rclone.zip"
    kit_unzip "$TMP/rclone.zip" "rclone-v$RCLONE_VERSION-osx-arm64/rclone" "$TMP/rclone"
    install -m 755 "$TMP/rclone" "$dir/rclone"
  fi
}

# The session kit (card 250c12a80637c1f6bb4619e1): the pinned CLI utilities every session's PATH
# must reach — `timeout`, which steering_test.sh runs every guard under (uutils coreutils'
# multi-call binary, dispatched by a `timeout` symlink), ripgrep (brain_words_test.sh searches with
# it), jq (the release scripts parse with it), gitleaks (check-secrets.sh refuses a commit without
# it), gh (the enroll verbs and the forge grant run it), git-lfs (the pre-push guard refuses a
# new branch without it, and a clone of a repository that tracks files in LFS needs it), the
# convenience set doc 201 put on hosts by hand — fd, tree, yq, shellcheck, shfmt, ast-grep and
# delta. One versioned tree per tool under the
# agent's tools, linked into ~/.local/bin — the first directory the PATH a launch gets reads
# (machine_harness.CLI_DIRS) — only where no working install of the name stands anywhere a session
# looks: the kit fills a fresh host's gaps and never shadows a host's own install, older or newer,
# only a broken one. machine/internal/sessionkit's test holds these pins one value with its own.
# tmux, the agent's terminal multiplexer, and the relocatable libraries its conda-forge build
# links through @rpath: libevent_core, ncurses' tinfo, utf8proc, jemalloc and libc++. No vendor
# ships a macOS tmux binary and brew has no modern Intel bottle, so the kit downloads these
# digest-pinned artifacts for both Mac architectures; Linux tmux stays the machine package set's.
TMUX_VERSION=3.8
TMUX_DARWIN_ARM64_SHA256=d8c40a9a66271b94065731e5ca56a1e26dab333f57b4442764b69ea78d998548
TMUX_DARWIN_AMD64_SHA256=905901d98020eab7ad5429603798f338fdc45e12dbcdf588387408d42bf54a2c
TMUX_LIBEVENT_DARWIN_ARM64_SHA256=432495ff85bd3b1cb9eaf565d92eea73f190007d15b940578ca488dbf9413849
TMUX_LIBEVENT_DARWIN_AMD64_SHA256=14e06341544cb865367e0e2c7667b831e7e9f85287f323f9318d4970c9e0e8e0
TMUX_NCURSES_DARWIN_ARM64_SHA256=7024a48c8c0d0114ed4ab53c76bf9275d50e91ba7cea367a9aead638d3c29c68
TMUX_NCURSES_DARWIN_AMD64_SHA256=12c1d676b9a0e8109b576672519312c5428308f3f3d7706f8717e2f536d5d9e7
TMUX_UTF8PROC_DARWIN_ARM64_SHA256=440e5fbb6b42f29f2ce0b62834fc21eca85c7aaa0c8bdd79aeb72905e4b07e07
TMUX_UTF8PROC_DARWIN_AMD64_SHA256=066b8b023a4044c6b8bc29b810c054458a951a74941abef8bd26c4f8b315d417
TMUX_JEMALLOC_DARWIN_ARM64_SHA256=19fc8a12343b6f0af378fdf4574c444016050eb1a9b4fdb588b86e0e14a14f66
TMUX_JEMALLOC_DARWIN_AMD64_SHA256=2917501b17a97342c2623d3c3384523c3d00857fdca127e171bd95a90143a9b6
TMUX_LIBCXX_DARWIN_ARM64_SHA256=b9bad452e3e1d0cc597d907681461341209cb7576178d5c1933026a650b381d1
TMUX_LIBCXX_DARWIN_AMD64_SHA256=9bba2ce10e1c390a4091ca48fab0c71c010f6526c27ac2da53399940ad4c113f
# zstd 1.5.2 is the bootstrap decompressor alone: its package is tar.bz2, which stock tar reads,
# and the authenticated .conda bytes it then unpacks are already digest-checked.
TMUX_ZSTD_DARWIN_ARM64_SHA256=664f7e6b46cfff6022504eafdef26b4ac0f388fa39d682e64da9a7dbfe33fb56
TMUX_ZSTD_DARWIN_AMD64_SHA256=acf19719a0a4b7534532166f84346709fdb8ccf960bc6c19ac3b437177e95dde
SESSION_COREUTILS_VERSION=0.12.0
SESSION_COREUTILS_DARWIN_ARM64_SHA256=7caea447564405b3eb50cce2a89d314df07d1b7a67090dc4cc7c82eba7014052
SESSION_COREUTILS_DARWIN_AMD64_SHA256=a845b274f91c23b779f097e15045f4bf7cbcf99d6e62e6878d9db816e6887586
SESSION_COREUTILS_LINUX_AMD64_SHA256=e08bd526f3c14717b145dfed4dbff5545848ca67a9b940be7ff7de5afea32786
SESSION_COREUTILS_LINUX_ARM64_SHA256=8ded600eb3f6099d9f085d0e1ba8a5c002b8df1929d7f6c86d9cd03355ac3c5f
RG_VERSION=15.2.0
RG_DARWIN_ARM64_SHA256=3750b2e93f37e0c692657da574d7019a101c0084da05a790c83fd335bad973e4
RG_DARWIN_AMD64_SHA256=af7825fcc69a2afc7a7aea55fc9af90e26421d8f20fe59df32e233c0b8a231c1
RG_LINUX_AMD64_SHA256=33e15bcf1624b25cdd2a55813a47a2f95dbe126268203e76aa6a585d1e7b149c
RG_LINUX_ARM64_SHA256=800b1e7206afe799dfb5a6901f23147cfaabe0e52210538100f61e86e1740915
JQ_VERSION=1.8.2
JQ_DARWIN_ARM64_SHA256=2d75340ba57a4b4b4c8708a21c2dc8e958a48aaa8bba13b27f77f6e4c0eca07e
JQ_DARWIN_AMD64_SHA256=e94b266e3c26690550006abe63152b782280f4e14374accdf04cbde844f00bc0
JQ_LINUX_AMD64_SHA256=b1c22172dd303f3be49e935aa56aa48a8b7a46e0bc838b4997d3bb451495870f
JQ_LINUX_ARM64_SHA256=8b85c817833814ddca00a144c33705546355afccf0cf39b188f3cdb48b852309
GITLEAKS_VERSION=8.30.1
GITLEAKS_DARWIN_ARM64_SHA256=b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5
GITLEAKS_DARWIN_AMD64_SHA256=dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709
GITLEAKS_LINUX_AMD64_SHA256=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
GITLEAKS_LINUX_ARM64_SHA256=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080
GH_VERSION=2.103.2
GH_DARWIN_ARM64_SHA256=5416000f5d17580a187339e0c4068a01ca5c87f7d4fe6ca64933696f967bc418
GH_DARWIN_AMD64_SHA256=2dc7f1fc4761f96732995f6e4f4c6b4d705f2635da4126620c8b30eaa67b9c98
GH_LINUX_AMD64_SHA256=62ccf747115ddc61237efffdde66a3c8f70ba249433dc64f70801089b59c59c8
GH_LINUX_ARM64_SHA256=4c3e99a50bd8b181a3fe9d69b25dd978bac768148d88f01507c6b4d1ef61a443
GIT_LFS_VERSION=3.8.1
GIT_LFS_DARWIN_ARM64_SHA256=0ba10e897e0496412cd86eacaed4ed554c97ddc29bc5c709d28faa5eaaa2222c
GIT_LFS_DARWIN_AMD64_SHA256=4292b3518e717e53c20a6c2c0696e2069a21e97500ad14b80b06bd52de8f3b72
GIT_LFS_LINUX_AMD64_SHA256=e72cf723a4a660438862282e8aecf3885fc8123e88bfcad534cf6b941a354b75
GIT_LFS_LINUX_ARM64_SHA256=67895dd77b63329796bc5efdd47b57f218e1f7b98717ebaf936a8238dbcaec0f
FD_VERSION=10.5.2
FD_DARWIN_ARM64_SHA256=81bf98a16d3d7230e4a9123fcede243d71ea31a577113476ed43f1cdf4773162
FD_DARWIN_AMD64_SHA256=0f02e6000a8c896cd254cf4dccc7da1e604e77a32c6783609eed5e4cb07785e3
FD_LINUX_AMD64_SHA256=7e2d07fa2b8807642aaec67b7e2972a9fbe4db26fcb340a7372392db42b26694
FD_LINUX_ARM64_SHA256=63ea52cb31586e6d98efa2f06d73d542f16c7d0c4af0f07b579aaf9714cf907a
# tree publishes source only: the one kit tool built where it installs, needing make and cc.
TREE_VERSION=2.2.1
TREE_SOURCE_SHA256=70d9c6fc7c5f4cb1f7560b43e2785194594b9b8f6855ab53376f6bd88667ee04
YQ_VERSION=4.54.3
YQ_DARWIN_ARM64_SHA256=a2aebb93b5bdcb61bb76f630e42a0ef6a3ee10842a6516cd7b9e4080786ec593
YQ_DARWIN_AMD64_SHA256=96d5105ffd693d6845c54fbd825b2d1bbdb8619e0a2ce6af95e5654e841e0984
YQ_LINUX_AMD64_SHA256=129534601871538efe0ba4c5e62a34fb1d5f469bcb975c4fddeb467d82974973
YQ_LINUX_ARM64_SHA256=89f69310b61b68d1245065a1241d1fc843f7a36cd6103ffd77ad987613bd1b67
SHELLCHECK_VERSION=0.11.0
SHELLCHECK_DARWIN_ARM64_SHA256=56affdd8de5527894dca6dc3d7e0a99a873b0f004d7aabc30ae407d3f48b0a79
SHELLCHECK_DARWIN_AMD64_SHA256=3c89db4edcab7cf1c27bff178882e0f6f27f7afdf54e859fa041fca10febe4c6
SHELLCHECK_LINUX_AMD64_SHA256=8c3be12b05d5c177a04c29e3c78ce89ac86f1595681cab149b65b97c4e227198
SHELLCHECK_LINUX_ARM64_SHA256=12b331c1d2db6b9eb13cfca64306b1b157a86eb69db83023e261eaa7e7c14588
SHFMT_VERSION=3.14.1
SHFMT_DARWIN_ARM64_SHA256=b7c872db63553ccffc7253aba3ed7d4885a27d83f1ba567b1138c6315a5847e5
SHFMT_DARWIN_AMD64_SHA256=d33eee0da0f92835b3562e9767a05cee7e4eaeef47daa03bfd09da17b4b590a6
SHFMT_LINUX_AMD64_SHA256=76e77641faa025814b77f153b29796b8e6fa2fca03e0c76a691608b86c7ea7bf
SHFMT_LINUX_ARM64_SHA256=5f2db09dae91fca848f7adbdd014632e921a383863a2ad7e0450ad3aba0c6489
ASTGREP_VERSION=0.51.3
ASTGREP_DARWIN_ARM64_SHA256=7954eab1e2803d1485f263377be7f359db6d3915312b5d773cd575eb009330b1
ASTGREP_DARWIN_AMD64_SHA256=af04ed50179e51316a0139b8bb39502a3841d6c8e9fd9a4bac40987a8c7c3acd
ASTGREP_LINUX_AMD64_SHA256=22803eb0c5bf83164fb7fd76d4721d355ecf0c8466ef47342c1ec7d80897ca47
ASTGREP_LINUX_ARM64_SHA256=5b44fd68e78744934b359b07badce347d4197ed50b341d50f1f99d056ecedb08
DELTA_VERSION=0.21.2
DELTA_DARWIN_ARM64_SHA256=ac78b8953c5087852437bfa0abfcc7908db1f7a7b7ab0e39e114a9454bb335a4
# delta ships no x86_64-apple-darwin archive at 0.21.2: a darwin-amd64 host names the gap and goes on.
DELTA_LINUX_AMD64_SHA256=5d41046c4ada17e7d080e1e5dbbd46544146bb5597e2ab56881a8c594272cd06
DELTA_LINUX_ARM64_SHA256=36dca3ddb293d2fa635aa2bf9c53c0ba2d38dcd749290d81c6685974cf3799c4

kit_platform() {  # the pins' name for this host, refused where none is pinned
  case "$(uname -s):$(uname -m)" in
    Darwin:arm64) echo darwin-arm64 ;;
    Darwin:x86_64) echo darwin-amd64 ;;
    Linux:x86_64) echo linux-amd64 ;;
    Linux:aarch64) echo linux-arm64 ;;
    *) echo "runtime: no session kit for $(uname -s)/$(uname -m)" >&2; return 1 ;;
  esac
}

kit_sha() {  # <prefix>: the pin for this host, as its <prefix>_<PLATFORM>_SHA256 variable
  local name="${1}_$(kit_platform | tr 'a-z-' 'A-Z_')_SHA256"
  printf '%s' "${!name}"
}

kit_pinned() {  # <prefix>: this host's platform carries a pin for the tool
  [ -n "$(kit_sha "$1")" ]
}

# A kit extract reads $archive into $tree: the tool's binary at $tree/bin/<name>. One per archive
# shape, so kit_staged stays the one path that stages, verifies and swaps.
kit_extract_coreutils() {
  tar -xzf "$archive" -C "$tree" --strip-components=1 && ln -sfn ../coreutils "$tree/bin/timeout"
}
kit_extract_rg() { tar -xzf "$archive" -C "$tree/bin" --strip-components=1; }
kit_extract_jq() { cp "$archive" "$tree/bin/jq" && chmod 755 "$tree/bin/jq"; }
kit_extract_gitleaks() { tar -xzf "$archive" -C "$tree/bin" gitleaks; }
kit_extract_gh() {  # gh ships zips for macOS and tarballs for Linux
  case "$archive" in
    *.zip) kit_unzip "$archive" '*/bin/gh' "$tree/bin/gh" && chmod 755 "$tree/bin/gh" ;;
    *) kit_tar_member -xzf '*/bin/gh' gh ;;
  esac
}

kit_extract_gitlfs() {  # a zip for macOS, a tarball for Linux: the binary is at git-lfs-<version>/git-lfs
  # The staged archive carries no extension, so a zip is known by its magic.
  case "$(head -c 2 "$archive")" in
    PK) kit_unzip "$archive" '*/git-lfs' "$tree/bin/git-lfs" && chmod 755 "$tree/bin/git-lfs" ;;
    *) tar -xzf "$archive" -C "$tree/bin" --strip-components=1 "git-lfs-$GIT_LFS_VERSION/git-lfs" ;;
  esac
}

# kit_tar_member copies the one file whose path matches <pattern> out of the archive into bin as
# <name>. A member pattern on tar's own command line is a wildcard to bsdtar and a literal name to
# GNU tar, which refuses it (release run 44760495621), so the whole archive unpacks and find matches.
kit_tar_member() {  # <tar flags> <find -path pattern> <name>
  local x="$archive.d" f
  mkdir -p "$x" && tar "$1" "$archive" -C "$x" || return 1
  f=$(find "$x" -type f -path "$x/$2" | head -1)
  [ -n "$f" ] && cp "$f" "$tree/bin/$3" && chmod 755 "$tree/bin/$3"
}

kit_extract_fd() { kit_tar_member -xzf '*/fd' fd; }
kit_extract_yq() { cp "$archive" "$tree/bin/yq" && chmod 755 "$tree/bin/yq"; }
kit_extract_shfmt() { cp "$archive" "$tree/bin/shfmt" && chmod 755 "$tree/bin/shfmt"; }
kit_extract_shellcheck() { kit_tar_member -xJf '*/shellcheck' shellcheck; }
kit_extract_astgrep() {  # the app zip holds sg beside it, a name upstream deprecates: kept is ast-grep
  kit_unzip "$archive" ast-grep "$tree/bin/ast-grep" && chmod 755 "$tree/bin/ast-grep"
}
kit_extract_delta() { kit_tar_member -xzf '*/delta' delta; }

kit_extract_tree() {  # the one kit tool built from source: a host without a compiler names why
  local lacking
  lacking=$(for t in make cc; do command -v "$t" >/dev/null 2>&1 || printf ' %s' "$t"; done)
  [ -z "$lacking" ] || {
    echo "runtime: tree needs make and a C compiler to build; this host's PATH lacks:$lacking" >&2
    return 1
  }
  kit_developer_tools tree make cc || return 1
  tar -xzf "$archive" -C "$stage" || return 1
  ( cd "$stage/unix-tree-$TREE_VERSION" && make -s CC=cc tree >/dev/null 2>&1 ) || {
    echo "runtime: tree $TREE_VERSION did not build" >&2
    return 1
  }
  install -m 755 "$stage/unix-tree-$TREE_VERSION/tree" "$tree/bin/tree"
}

# kit_unzip writes the member of <zip> that <pattern> names to <dest>. macOS's python3 is a shim
# that raises an install dialog until the Command Line Tools are there; its unzip is not.
kit_unzip() {  # <zip> <pattern> <dest>
  if command -v unzip >/dev/null 2>&1; then unzip -p "$1" "$2" >"$3"; return; fi
  python3 -c 'import fnmatch, sys, zipfile; z = zipfile.ZipFile(sys.argv[1]); open(sys.argv[3], "wb").write(z.read(next(n for n in z.namelist() if fnmatch.fnmatchcase(n, sys.argv[2]))))' "$@"
}

# kit_developer_tools is whether macOS can build <name> from source with <tool>...: without a
# developer directory, /usr/bin's make, cc and xcrun are shims that raise an install dialog.
kit_developer_tools() {  # <name> <tool>...
  local name=$1 tool
  shift
  [ "$(uname -s)" != Darwin ] || xcode-select -p >/dev/null 2>&1 && return
  for tool in "$@"; do
    case "$(command -v "$tool")" in
      "${KIT_SHIM_DIR:-/usr/bin}"/*|"")
        echo "runtime: $name is built from source and waits for the Command Line Tools (xcode-select --install)" >&2
        return 1 ;;
    esac
  done
}

# kit_conda_payload unpacks the payload tar.zst inside a .conda artifact, itself a zip. The pinned
# bootstrap zstd decompresses the payload; the artifact was digest-checked before this ran.
kit_conda_payload() {  # <artifact> <dest> <zstd>; payload lands at <dest>/payload
  local artifact=$1 dest=$2 zstd=$3 payload
  mkdir -p "$dest" || return 1
  payload="$dest/payload.tar.zst"
  kit_unzip "$artifact" 'pkg-*.tar.zst' "$payload" || return 1
  mkdir -p "$dest/payload" || return 1
  "$zstd" -d -q -c "$payload" >"$dest/payload.tar" && tar -xf "$dest/payload.tar" -C "$dest/payload"
}

# tmux's own package is only bin/tmux; the libraries its @rpath loader path expects beside bin in
# ../lib and the small terminfo set are the rest of the tree. The binaries are published already
# linked through @rpath and ad-hoc signed, so installing them is copying, not relocation.
install_tmux_kit() {  # <tools> <platform>
  local tools=$1 platform=$2 stage tree subdir base package artifact sha
  local tmux_pkg tmux_sha libevent_pkg libevent_sha ncurses_pkg ncurses_sha zstd_bin
  local utf8proc_pkg utf8proc_sha jemalloc_pkg jemalloc_sha libcxx_pkg libcxx_sha zstd_pkg zstd_sha
  case "$platform" in
    darwin-arm64)
      subdir=osx-arm64
      tmux_pkg='tmux-3.8_-hc4b1208_2.conda' tmux_sha=$TMUX_DARWIN_ARM64_SHA256
      libevent_pkg='libevent-2.1.13-h4b5715a_0.conda' libevent_sha=$TMUX_LIBEVENT_DARWIN_ARM64_SHA256
      ncurses_pkg='ncurses-6.6-he64c551_1.conda' ncurses_sha=$TMUX_NCURSES_DARWIN_ARM64_SHA256
      utf8proc_pkg='libutf8proc-2.12.0-habab8cb_0.conda' utf8proc_sha=$TMUX_UTF8PROC_DARWIN_ARM64_SHA256
      jemalloc_pkg='libjemalloc-5.4.0-h6111c0a_0.conda' jemalloc_sha=$TMUX_JEMALLOC_DARWIN_ARM64_SHA256
      libcxx_pkg='libcxx-21.1.3-hf598326_0.conda' libcxx_sha=$TMUX_LIBCXX_DARWIN_ARM64_SHA256
      zstd_pkg='zstd-1.5.2-h8128057_4.tar.bz2' zstd_sha=$TMUX_ZSTD_DARWIN_ARM64_SHA256
      ;;
    darwin-amd64)
      subdir=osx-64
      tmux_pkg='tmux-3.8_-hc40d260_2.conda' tmux_sha=$TMUX_DARWIN_AMD64_SHA256
      libevent_pkg='libevent-2.1.13-hf6fecaa_0.conda' libevent_sha=$TMUX_LIBEVENT_DARWIN_AMD64_SHA256
      ncurses_pkg='ncurses-6.6-hcc0dc9a_1.conda' ncurses_sha=$TMUX_NCURSES_DARWIN_AMD64_SHA256
      utf8proc_pkg='libutf8proc-2.12.0-hbc9d7db_0.conda' utf8proc_sha=$TMUX_UTF8PROC_DARWIN_AMD64_SHA256
      jemalloc_pkg='libjemalloc-5.4.0-h6e061ac_0.conda' jemalloc_sha=$TMUX_JEMALLOC_DARWIN_AMD64_SHA256
      libcxx_pkg='libcxx-21.1.3-h3d58e20_0.conda' libcxx_sha=$TMUX_LIBCXX_DARWIN_AMD64_SHA256
      zstd_pkg='zstd-1.5.2-hfa58983_4.tar.bz2' zstd_sha=$TMUX_ZSTD_DARWIN_AMD64_SHA256
      ;;
    *) return 0 ;;
  esac
  stage=$(mktemp -d "$tools/.kit-tmux-$TMUX_VERSION.XXXXXX") || return 1
  tree="$stage/tree"
  mkdir -p "$tree/bin" "$tree/lib" "$tree/share/terminfo"
  base="https://conda.anaconda.org/conda-forge/$subdir"
  fetch "$base/$zstd_pkg" "$zstd_sha" "$stage/zstd.tar.bz2" || { rm -rf "$stage"; return 1; }
  mkdir -p "$stage/zstd" && tar -xf "$stage/zstd.tar.bz2" -C "$stage/zstd" || {
    rm -rf "$stage"
    echo "runtime: tmux's zstd package did not unpack" >&2
    return 1
  }
  zstd_bin="$stage/zstd/bin/zstd"
  [ -x "$zstd_bin" ] || { rm -rf "$stage"; echo "runtime: tmux's zstd package holds no zstd" >&2; return 1; }
  for package in tmux libevent ncurses utf8proc jemalloc libcxx; do
    case "$package" in
      tmux) artifact=$tmux_pkg sha=$tmux_sha ;;
      libevent) artifact=$libevent_pkg sha=$libevent_sha ;;
      ncurses) artifact=$ncurses_pkg sha=$ncurses_sha ;;
      utf8proc) artifact=$utf8proc_pkg sha=$utf8proc_sha ;;
      jemalloc) artifact=$jemalloc_pkg sha=$jemalloc_sha ;;
      *) artifact=$libcxx_pkg sha=$libcxx_sha ;;
    esac
    fetch "$base/$artifact" "$sha" "$stage/$package.conda" || { rm -rf "$stage"; return 1; }
    kit_conda_payload "$stage/$package.conda" "$stage/$package" "$zstd_bin" || {
      rm -rf "$stage"
      echo "runtime: tmux's $package package did not unpack" >&2
      return 1
    }
  done
  cp "$stage/tmux/payload/bin/tmux" "$tree/bin/tmux.real" &&
    cp "$stage/libevent/payload/lib/libevent_core-2.1.7.dylib" "$tree/lib/" &&
    cp "$stage/ncurses/payload/lib/libtinfow.6.dylib" "$tree/lib/" &&
    cp -L "$stage/utf8proc/payload/lib/libutf8proc.3.dylib" "$tree/lib/libutf8proc.3.dylib" &&
    cp "$stage/jemalloc/payload/lib/libjemalloc.2.dylib" "$tree/lib/" &&
    cp -L "$stage/libcxx/payload/lib/libc++.1.dylib" "$tree/lib/libc++.1.dylib" || {
      rm -rf "$stage"
      echo "runtime: tmux's tree did not assemble" >&2
      return 1
    }
  # ncurses' compiled-in terminfo root is the build machine's. The wrapper points at this subset
  # first, then any caller's own list and macOS's; the pane's command itself is still explicit.
  for term in 61/ansi 6c/linux 73/screen 73/screen-256color 74/tmux 74/tmux-256color 76/vt100 78/xterm 78/xterm-256color; do
    if [ -f "$stage/ncurses/payload/share/terminfo/$term" ]; then
      mkdir -p "$tree/share/terminfo/$(dirname "$term")"
      cp "$stage/ncurses/payload/share/terminfo/$term" "$tree/share/terminfo/$term"
    fi
  done
  cat >"$tree/bin/tmux" <<'TMUX_WRAPPER'
#!/bin/sh
self=$0
case $self in
  /*) ;;
  *) self=$(command -v "$self" 2>/dev/null || printf '%s' "$self") ;;
esac
while [ -L "$self" ]; do
  parent=$(CDPATH= cd -P "$(dirname "$self")" 2>/dev/null && pwd -P) || exit 1
  link=$(readlink "$self") || exit 1
  case $link in
    /*) self=$link ;;
    *) self=$parent/$link ;;
  esac
done
here=$(CDPATH= cd -P "$(dirname "$self")" 2>/dev/null && pwd -P) || exit 1
root=${here%/bin}
TERMINFO_DIRS="$root/share/terminfo${TERMINFO_DIRS:+:$TERMINFO_DIRS}:/usr/share/terminfo"
export TERMINFO_DIRS
exec "$here/tmux.real" "$@"
TMUX_WRAPPER
  chmod 755 "$tree/bin/tmux" "$tree/bin/tmux.real"
  if [ "$("$tree/bin/tmux" -V 2>/dev/null)" != "tmux $TMUX_VERSION" ] || [ ! -f "$tree/share/terminfo/78/xterm-256color" ]; then
    rm -rf "$stage"
    echo "runtime: tmux $TMUX_VERSION did not answer its pin after install" >&2
    return 1
  fi
  rm -rf "$tools/tmux-$TMUX_VERSION" && mv "$tree" "$tools/tmux-$TMUX_VERSION" && rm -rf "$stage"
}

# kit_staged installs one tool the way install_opencode does: fetched to a private stage, made to
# answer its own bin, and only then moved in place as <tools>/<name>; a failed fetch or install
# leaves any earlier tree as it was, never half a tree the resolver would take.
kit_staged() {  # <tools> <name> <url> <sha256> <extract fn> <verify command in bin...>
  local tools=$1 name=$2 url=$3 sha=$4 extract=$5 stage archive tree
  shift 5
  stage=$(mktemp -d "$tools/.kit-$name.XXXXXX") || return 1
  fetch "$url" "$sha" "$stage/archive" || { rm -rf "$stage"; return 1; }
  archive="$stage/archive" tree="$stage/tree"
  mkdir -p "$tree/bin"
  "$extract" || { rm -rf "$stage"; echo "runtime: $name did not unpack" >&2; return 1; }
  ( cd "$tree/bin" && "$@" >/dev/null 2>&1 ) || {
    rm -rf "$stage"
    echo "runtime: $name did not answer its pin after install" >&2
    return 1
  }
  rm -rf "$tools/$name" && mv "$tree" "$tools/$name" && rm -rf "$stage"
}

# link_kit puts name in bin_dir when no working install of it stands where a session looks: the CLI
# directories and the PATH, as machine_harness.CLI_DIRS orders them. A link of ours is re-decided —
# dropped when a host install takes the name over, rewritten when its target moves. Anything else
# already at the link is a person's own and never touched.
link_kit() {  # <name> <version flag> <target> <bin_dir>
  local name=$1 flag=$2 target=$3 dir=$4 found link
  link="$dir/$name"
  [ -x "$target" ] || return 0  # a tool this pass did not install links nothing
  mkdir -p "$dir"
  if [ -e "$link" ] || [ -L "$link" ]; then
    case "$(readlink "$link" 2>/dev/null)" in
      "$SESSION_TOOLS"/*) rm -f "$link" ;;  # ours: decided again below
      *) return 0 ;;  # the host's own: never touched
    esac
  fi
  found=$(PATH="$dir:/opt/homebrew/bin:$PATH" command -v "$name" 2>/dev/null || true)
  if [ -n "$found" ] && "$found" "$flag" >/dev/null 2>&1; then return 0; fi
  ln -sfn "$target" "$link"
}

# other_zcode prints the first zcode on <search path> that is not `2mw2lt zcode`'s own: a person's,
# which is never run here, only found.
other_zcode() {  # <search path> <shim>
  local rest="$1:" dir path
  # Split as the shell searches it: no name read as a pattern, an empty entry the current directory.
  while [ -n "$rest" ]; do
    dir=${rest%%:*}
    rest=${rest#*:}
    path=${dir:-.}/zcode
    [ -f "$path" ] && [ -x "$path" ] || continue
    [ "$path" -ef "$2" ] && continue
    case "$path $(readlink "$path" 2>/dev/null)" in *"/.local/share/2mw2lt-agent/"*) continue ;; esac
    printf '%s\n' "$path"
    return 0
  done
  return 1
}

# zcode_command links `zcode` for whoever uses the agent's login to `2mw2lt zcode`, through a script of
# its own under <tools>: it runs the current release's binary, or a zcode of the person's own where the
# PATH it is run on has one. Theirs in <bin_dir> is left as it is.
zcode_command() {  # <tools> <bin_dir>
  local shim=$1/command-zcode/zcode link=$2/zcode
  mkdir -p "$1/command-zcode" "$2"
  {
    echo '#!/bin/sh'
    declare -f other_zcode
    cat <<'SH'
if theirs=$(other_zcode "$PATH" "$0"); then
  echo "zcode: you have your own zcode at $theirs, so this runs it" >&2
  exec "$theirs" "$@"
fi
# Which release to run is read with the system's own uname: a PATH that lacks it is still a person's.
uname=/usr/bin/uname
[ -x "$uname" ] || uname=/bin/uname
case "$("$uname" -s)" in
  Darwin) os=darwin ;;
  Linux) os=linux ;;
  *) echo "zcode: $uname did not name this system, so no release can be picked" >&2; exit 69 ;;
esac
arch=$("$uname" -m)
case "$arch" in x86_64) arch=amd64 ;; aarch64) arch=arm64 ;; esac
bin=$HOME/.local/share/2mw2lt-agent/current/bin
# The release holds the agent's architecture, which a translated shell does not name.
for exe in "$bin/$os-$arch/2mw2lt" "$bin/$os"-*/2mw2lt; do
  [ -x "$exe" ] && exec "$exe" zcode "$@"
done
echo "zcode: the 2mw2lt agent has no release installed here" >&2
exit 69
SH
  } > "$shim.new"
  chmod 755 "$shim.new"
  mv "$shim.new" "$shim"
  if [ "$(readlink "$link" 2>/dev/null)" = "$shim" ]; then
    rm -f "$link"  # ours: decided again below
  elif [ -e "$link" ] || [ -L "$link" ]; then
    echo "agent-tools: $link is a zcode of this host's own, which is left as it is"
    return 0
  fi
  ln -s "$shim" "$link"
}

# A tool's install, in a subshell of its own since fetch exits. One that fails leaves why under
# <tools>/kit-why/<tool>, led by the code the census carries (doc 201); one that lands removes it.
kit_try() {  # <tool> <installer> [args...]
  local tool=$1 why="$SESSION_TOOLS/kit-why" said code=install line
  shift
  mkdir -p "$why" 2>/dev/null || true
  if ! said=$(mktemp "$why/.said.XXXXXX" 2>/dev/null); then ( "$@" ); return; fi
  if ( "$@" ) 2>"$said"; then
    cat "$said" >&2
    rm -f "$said" "$why/$tool"
    return 0
  fi
  cat "$said" >&2
  line=$(sed -n 's/^runtime: //p' "$said" | tail -n 1)
  case "$line" in
    *" not fetched: "*|*" does not match its pinned digest"*) code=download ;;
  esac
  printf '%s: %s\n' "$code" "${line:-its install said nothing}" >"$said" && mv "$said" "$why/$tool" || rm -f "$said"
  return 1
}

install_session_kit() {  # <tools> <bin_dir>; every tool on every OS, linked where the host has none
  local tools=$1 dir=$2 platform archive
  platform=$(kit_platform) || return 0  # a host the pins do not cover goes on without the kit
  mkdir -p "$tools"
  SESSION_TOOLS=$tools
  case "$platform" in
    darwin-*)
      if [ "$("$tools/tmux-$TMUX_VERSION/bin/tmux" -V 2>/dev/null)" != "tmux $TMUX_VERSION" ]; then
        if ! kit_try tmux install_tmux_kit "$tools" "$platform"; then
          echo "runtime: the kit's tmux not installed this pass; the next activation retries" >&2
        fi
      fi
      ;;
  esac
  if [ "$("$tools/coreutils-$SESSION_COREUTILS_VERSION/bin/timeout" --version 2>/dev/null | sed -n 1p)" \
     != "timeout (uutils coreutils) $SESSION_COREUTILS_VERSION" ]; then
    case "$platform" in
      darwin-arm64) archive=aarch64-apple-darwin ;;
      darwin-amd64) archive=x86_64-apple-darwin ;;
      linux-arm64) archive=aarch64-unknown-linux-gnu ;;
      *) archive=x86_64-unknown-linux-gnu ;;
    esac
    if ! kit_try timeout kit_staged "$tools" "coreutils-$SESSION_COREUTILS_VERSION" \
      "https://github.com/uutils/coreutils/releases/download/$SESSION_COREUTILS_VERSION/coreutils-$SESSION_COREUTILS_VERSION-$archive.tar.gz" \
      "$(kit_sha SESSION_COREUTILS)" kit_extract_coreutils ./timeout --version; then
      echo "runtime: the kit's timeout not installed this pass; the next activation retries" >&2
    fi
  fi
  if [ "$("$tools/rg-$RG_VERSION/bin/rg" --version 2>/dev/null | sed -n 1p | cut -d' ' -f1-2)" != "ripgrep $RG_VERSION" ]; then
    case "$platform" in
      darwin-arm64) archive=aarch64-apple-darwin ;;
      darwin-amd64) archive=x86_64-apple-darwin ;;
      linux-arm64) archive=aarch64-unknown-linux-musl ;;
      *) archive=x86_64-unknown-linux-musl ;;
    esac
    if ! kit_try rg kit_staged "$tools" "rg-$RG_VERSION" \
      "https://github.com/BurntSushi/ripgrep/releases/download/$RG_VERSION/ripgrep-$RG_VERSION-$archive.tar.gz" \
      "$(kit_sha RG)" kit_extract_rg ./rg --version; then
      echo "runtime: the kit's ripgrep not installed this pass; the next activation retries" >&2
    fi
  fi
  if [ "$("$tools/jq-$JQ_VERSION/bin/jq" --version 2>/dev/null)" != "jq-$JQ_VERSION" ]; then
    case "$platform" in
      darwin-arm64) archive=macos-arm64 ;;
      darwin-amd64) archive=macos-amd64 ;;
      linux-arm64) archive=linux-arm64 ;;
      *) archive=linux-amd64 ;;
    esac
    if ! kit_try jq kit_staged "$tools" "jq-$JQ_VERSION" \
      "https://github.com/jqlang/jq/releases/download/jq-$JQ_VERSION/jq-$archive" \
      "$(kit_sha JQ)" kit_extract_jq ./jq --version; then
      echo "runtime: the kit's jq not installed this pass; the next activation retries" >&2
    fi
  fi
  if [ "$("$tools/gitleaks-$GITLEAKS_VERSION/bin/gitleaks" version 2>/dev/null)" != "$GITLEAKS_VERSION" ]; then
    case "$platform" in
      darwin-arm64) archive=darwin_arm64 ;;
      darwin-amd64) archive=darwin_x64 ;;
      linux-arm64) archive=linux_arm64 ;;
      *) archive=linux_x64 ;;
    esac
    if ! kit_try gitleaks kit_staged "$tools" "gitleaks-$GITLEAKS_VERSION" \
      "https://github.com/gitleaks/gitleaks/releases/download/v$GITLEAKS_VERSION/gitleaks_${GITLEAKS_VERSION}_$archive.tar.gz" \
      "$(kit_sha GITLEAKS)" kit_extract_gitleaks ./gitleaks version; then
      echo "runtime: the kit's gitleaks not installed this pass; the next activation retries" >&2
    fi
  fi
  if [ "$("$tools/gh-$GH_VERSION/bin/gh" --version 2>/dev/null | sed -n 1p | cut -d' ' -f1-3)" != "gh version $GH_VERSION" ]; then
    case "$platform" in
      darwin-arm64) archive=macOS_arm64.zip ;;
      darwin-amd64) archive=macOS_amd64.zip ;;
      linux-arm64) archive=linux_arm64.tar.gz ;;
      *) archive=linux_amd64.tar.gz ;;
    esac
    if ! kit_try gh kit_staged "$tools" "gh-$GH_VERSION" \
      "https://github.com/cli/cli/releases/download/v$GH_VERSION/gh_${GH_VERSION}_$archive" \
      "$(kit_sha GH)" kit_extract_gh ./gh --version; then
      echo "runtime: the kit's gh not installed this pass; the next activation retries" >&2
    fi
  fi
  if [ "$("$tools/git-lfs-$GIT_LFS_VERSION/bin/git-lfs" version 2>/dev/null | cut -d' ' -f1)" != "git-lfs/$GIT_LFS_VERSION" ]; then
    case "$platform" in
      darwin-arm64) archive=darwin-arm64-v$GIT_LFS_VERSION.zip ;;
      darwin-amd64) archive=darwin-amd64-v$GIT_LFS_VERSION.zip ;;
      linux-arm64) archive=linux-arm64-v$GIT_LFS_VERSION.tar.gz ;;
      *) archive=linux-amd64-v$GIT_LFS_VERSION.tar.gz ;;
    esac
    if ! kit_try git-lfs kit_staged "$tools" "git-lfs-$GIT_LFS_VERSION" \
      "https://github.com/git-lfs/git-lfs/releases/download/v$GIT_LFS_VERSION/git-lfs-$archive" \
      "$(kit_sha GIT_LFS)" kit_extract_gitlfs ./git-lfs version; then
      echo "runtime: the kit's git-lfs not installed this pass; the next activation retries" >&2
    fi
  fi
  if [ "$("$tools/fd-$FD_VERSION/bin/fd" --version 2>/dev/null)" != "fd $FD_VERSION" ]; then
    case "$platform" in
      darwin-arm64) archive=aarch64-apple-darwin ;;
      darwin-amd64) archive=x86_64-apple-darwin ;;
      linux-arm64) archive=aarch64-unknown-linux-musl ;;
      *) archive=x86_64-unknown-linux-musl ;;
    esac
    if ! kit_try fd kit_staged "$tools" "fd-$FD_VERSION" \
      "https://github.com/sharkdp/fd/releases/download/v$FD_VERSION/fd-v$FD_VERSION-$archive.tar.gz" \
      "$(kit_sha FD)" kit_extract_fd ./fd --version; then
      echo "runtime: the kit's fd not installed this pass; the next activation retries" >&2
    fi
  fi
  if [ "$("$tools/tree-$TREE_VERSION/bin/tree" --version 2>/dev/null | cut -d' ' -f1-2)" != "tree v$TREE_VERSION" ]; then
    if ! kit_try tree kit_staged "$tools" "tree-$TREE_VERSION" \
      "https://gitlab.com/OldManProgrammer/unix-tree/-/archive/$TREE_VERSION/unix-tree-$TREE_VERSION.tar.gz" \
      "$TREE_SOURCE_SHA256" kit_extract_tree ./tree --version; then
      echo "runtime: the kit's tree not installed this pass; the next activation retries" >&2
    fi
  fi
  if [ "$("$tools/yq-$YQ_VERSION/bin/yq" --version 2>/dev/null)" != "yq (https://github.com/mikefarah/yq/) version v$YQ_VERSION" ]; then
    case "$platform" in
      darwin-arm64) archive=darwin_arm64 ;;
      darwin-amd64) archive=darwin_amd64 ;;
      linux-arm64) archive=linux_arm64 ;;
      *) archive=linux_amd64 ;;
    esac
    if ! kit_try yq kit_staged "$tools" "yq-$YQ_VERSION" \
      "https://github.com/mikefarah/yq/releases/download/v$YQ_VERSION/yq_$archive" \
      "$(kit_sha YQ)" kit_extract_yq ./yq --version; then
      echo "runtime: the kit's yq not installed this pass; the next activation retries" >&2
    fi
  fi
  if [ "$("$tools/shellcheck-$SHELLCHECK_VERSION/bin/shellcheck" --version 2>/dev/null | sed -n 's/^version: //p')" != "$SHELLCHECK_VERSION" ]; then
    case "$platform" in
      darwin-arm64) archive=darwin.aarch64 ;;
      darwin-amd64) archive=darwin.x86_64 ;;
      linux-arm64) archive=linux.aarch64 ;;
      *) archive=linux.x86_64 ;;
    esac
    if ! kit_try shellcheck kit_staged "$tools" "shellcheck-$SHELLCHECK_VERSION" \
      "https://github.com/koalaman/shellcheck/releases/download/v$SHELLCHECK_VERSION/shellcheck-v$SHELLCHECK_VERSION.$archive.tar.xz" \
      "$(kit_sha SHELLCHECK)" kit_extract_shellcheck ./shellcheck --version; then
      echo "runtime: the kit's shellcheck not installed this pass; the next activation retries" >&2
    fi
  fi
  if [ "$("$tools/shfmt-$SHFMT_VERSION/bin/shfmt" --version 2>/dev/null)" != "v$SHFMT_VERSION" ]; then
    case "$platform" in
      darwin-arm64) archive=darwin_arm64 ;;
      darwin-amd64) archive=darwin_amd64 ;;
      linux-arm64) archive=linux_arm64 ;;
      *) archive=linux_amd64 ;;
    esac
    if ! kit_try shfmt kit_staged "$tools" "shfmt-$SHFMT_VERSION" \
      "https://github.com/mvdan/sh/releases/download/v$SHFMT_VERSION/shfmt_v${SHFMT_VERSION}_$archive" \
      "$(kit_sha SHFMT)" kit_extract_shfmt ./shfmt --version; then
      echo "runtime: the kit's shfmt not installed this pass; the next activation retries" >&2
    fi
  fi
  if [ "$("$tools/ast-grep-$ASTGREP_VERSION/bin/ast-grep" --version 2>/dev/null)" != "ast-grep $ASTGREP_VERSION" ]; then
    case "$platform" in
      darwin-arm64) archive=aarch64-apple-darwin ;;
      darwin-amd64) archive=x86_64-apple-darwin ;;
      linux-arm64) archive=aarch64-unknown-linux-gnu ;;
      *) archive=x86_64-unknown-linux-gnu ;;
    esac
    if ! kit_try ast-grep kit_staged "$tools" "ast-grep-$ASTGREP_VERSION" \
      "https://github.com/ast-grep/ast-grep/releases/download/$ASTGREP_VERSION/app-$archive.zip" \
      "$(kit_sha ASTGREP)" kit_extract_astgrep ./ast-grep --version; then
      echo "runtime: the kit's ast-grep not installed this pass; the next activation retries" >&2
    fi
  fi
  if ! kit_pinned DELTA; then
    echo "runtime: the kit pins no git-delta for $platform; a session here goes without it" >&2
  elif [ "$("$tools/delta-$DELTA_VERSION/bin/delta" --version 2>/dev/null)" != "delta $DELTA_VERSION" ]; then
    case "$platform" in
      darwin-arm64) archive=aarch64-apple-darwin ;;
      linux-arm64) archive=aarch64-unknown-linux-gnu ;;
      *) archive=x86_64-unknown-linux-gnu ;;
    esac
    if ! kit_try delta kit_staged "$tools" "delta-$DELTA_VERSION" \
      "https://github.com/dandavison/delta/releases/download/$DELTA_VERSION/delta-$DELTA_VERSION-$archive.tar.gz" \
      "$(kit_sha DELTA)" kit_extract_delta ./delta --version; then
      echo "runtime: the kit's git-delta not installed this pass; the next activation retries" >&2
    fi
  fi
  link_kit tmux -V "$tools/tmux-$TMUX_VERSION/bin/tmux" "$dir"
  link_kit timeout --version "$tools/coreutils-$SESSION_COREUTILS_VERSION/bin/timeout" "$dir"
  link_kit rg --version "$tools/rg-$RG_VERSION/bin/rg" "$dir"
  link_kit jq --version "$tools/jq-$JQ_VERSION/bin/jq" "$dir"
  link_kit gitleaks version "$tools/gitleaks-$GITLEAKS_VERSION/bin/gitleaks" "$dir"
  link_kit gh --version "$tools/gh-$GH_VERSION/bin/gh" "$dir"
  link_kit git-lfs version "$tools/git-lfs-$GIT_LFS_VERSION/bin/git-lfs" "$dir"
  link_kit fd --version "$tools/fd-$FD_VERSION/bin/fd" "$dir"
  link_kit tree --version "$tools/tree-$TREE_VERSION/bin/tree" "$dir"
  link_kit yq --version "$tools/yq-$YQ_VERSION/bin/yq" "$dir"
  link_kit shellcheck --version "$tools/shellcheck-$SHELLCHECK_VERSION/bin/shellcheck" "$dir"
  link_kit shfmt --version "$tools/shfmt-$SHFMT_VERSION/bin/shfmt" "$dir"
  link_kit ast-grep --version "$tools/ast-grep-$ASTGREP_VERSION/bin/ast-grep" "$dir"
  link_kit delta --version "$tools/delta-$DELTA_VERSION/bin/delta" "$dir"
}

# The claude-code-proxy a claude-codex launcher speaks through (#8623): one instance per Codex
# login, written and started by the agent itself. A Linux agent host installs the binary here; a
# Mac's is the owner's own brew install (raine/claude-code-proxy), which the agent reports the
# absence of rather than installing.
CLAUDE_CODE_PROXY_VERSION=0.1.45
CLAUDE_CODE_PROXY_LINUX_X64_SHA256=71a600ff337061742bf5cee1c795f81025b91ebef097ecf5d496e8979c102d27

install_claude_code_proxy() {  # <bin_dir>
  local dir=$1
  [ "$(uname -s):$(uname -m)" = Linux:x86_64 ] || { echo "runtime: no pinned claude-code-proxy for $(uname -s)/$(uname -m)" >&2; return 1; }
  [ "$("$dir/claude-code-proxy" --version 2>/dev/null)" = "claude-code-proxy $CLAUDE_CODE_PROXY_VERSION" ] && return
  fetch "https://github.com/raine/claude-code-proxy/releases/download/v$CLAUDE_CODE_PROXY_VERSION/claude-code-proxy-linux-amd64.tar.gz" \
    "$CLAUDE_CODE_PROXY_LINUX_X64_SHA256" "$TMP/claude-code-proxy.tar.gz"
  tar -xzf "$TMP/claude-code-proxy.tar.gz" -C "$TMP" claude-code-proxy
  mkdir -p "$dir" && install -m 755 "$TMP/claude-code-proxy" "$dir/claude-code-proxy"
}

# Claude Code at the version the agent pins, for a CI job's plugin hooks module guard
# (steering/test/mod_test.sh), which a Linux runner is not excused from: the Linux layer lays it
# (.2mw2lt/ci/linux.sh), and a job VM without a layer of its recipe lays it in the job
# (.github/scripts/vm-tools.sh). The pin is machine/internal/claudecode/claudecode.go's, the one place
# steering/host/pins/claude.pin.json names, so the bump job moves this too. The digest is the one the
# bucket's manifest states for the platform, read over TLS as the agent's own stager reads it
# (machine/internal/claudecode/source.go), its signature unchecked; fetch checks the binary against it.
CLAUDE_CODE_BUCKET=https://downloads.claude.ai/claude-code-releases

claude_code_pin() {  # <repository root>
  local v
  v=$(sed -n 's/^const PinnedVersion = "\([0-9][0-9.]*\)".*/\1/p' "$1/machine/internal/claudecode/claudecode.go" 2>/dev/null)
  [ -n "$v" ] || { echo "runtime: $1/machine/internal/claudecode/claudecode.go names no PinnedVersion" >&2; return 1; }
  echo "$v"
}

codex_pin() {  # <repository root>
  local v
  v=$(sed -n 's/^const PinnedVersion = "\([0-9][0-9.]*\)".*/\1/p' "$1/machine/internal/codexcli/codexcli.go" 2>/dev/null)
  [ -n "$v" ] || { echo "runtime: $1/machine/internal/codexcli/codexcli.go names no PinnedVersion" >&2; return 1; }
  echo "$v"
}

# install_codex lays the Codex the agent pins by the agent's own keeper (machine/cmd/codexkeep over
# machine/internal/codexcli: OpenAI's package, held to the digest its release, its checksum file and GitHub's
# copy all name, opened to every account, and answering exactly the pin), built from the repository's
# source with the Go given. codex lands at <dir>/bin/codex. <dir> must be absent or empty, so nothing of anyone
# else's is ever taken for an install or removed: a caller that lays Codex again lays it into a fresh directory.
# The build reads the GOMODCACHE and GOCACHE the caller exports, and none of the caller's workspace, go env
# file, experiments or flags; the Go it runs, and that Go's own platform defaults, are the caller's. It fetches through the HTTPS proxy the caller's
# environment names, if any, handed to the keeper on its standard input, never its arguments, which every
# account can read; the paths it is given may be relative to the caller.
install_codex() {  # <dir> <repository root> <go>
  local dir=$1 root=$2 go=$3 version
  version=$(codex_pin "$root") || return 1
  case $dir in /*) ;; *) dir=$PWD/$dir ;; esac
  case $go in /*) ;; */*) go=$PWD/$go ;; esac
  printf '%s' "${HTTPS_PROXY:-${https_proxy:-}}" | (cd "$root/machine" && GOWORK=off GOENV=off GOEXPERIMENT= GOTOOLCHAIN=local GOFLAGS="-mod=readonly -modcacherw" CGO_ENABLED=0 \
    GOPROXY="${CODEX_GOPROXY:-https://proxy.golang.org,direct}" \
    "$go" run ./cmd/codexkeep --proxy-stdin "$dir" >/dev/null) \
    || { echo "runtime: codex $version was not laid in $dir" >&2; return 1; }
  echo "runtime: codex $version laid in $dir"
}

install_claude_code() {  # <dir> <version>; claude lands at <dir>/claude
  local dir=$1 version=$2 platform manifest sum said
  [ -n "$version" ] || { echo "runtime: no Claude Code version was named" >&2; return 1; }
  case "$(uname -s):$(uname -m)" in
    Linux:x86_64) platform=linux-x64 ;;
    Linux:aarch64) platform=linux-arm64 ;;
    *) echo "runtime: no Claude Code for $(uname -s)/$(uname -m)" >&2; return 1 ;;
  esac
  [ "$("$dir/claude" --version 2>/dev/null | cut -d' ' -f1)" = "$version" ] && return
  manifest=$TMP/claude-code-$version.json
  curl -fsSL --retry 3 --retry-all-errors --connect-timeout 30 --max-time 120 --speed-time 60 --speed-limit 1024 \
    -o "$manifest" "$CLAUDE_CODE_BUCKET/$version/manifest.json" \
    || { echo "runtime: the manifest of Claude Code $version not fetched: curl exited $?" >&2; return 1; }
  sum=$(jq -r --arg p "$platform" '.platforms[$p].checksum // empty' "$manifest") || sum=
  [ -n "$sum" ] || { echo "runtime: the manifest of Claude Code $version names no $platform digest" >&2; return 1; }
  fetch "$CLAUDE_CODE_BUCKET/$version/$platform/claude" "$sum" "$TMP/claude" || return
  mkdir -p "$dir" && install -m 755 "$TMP/claude" "$dir/claude" || return
  said=$("$dir/claude" --version 2>&1) || true
  [ "$(printf '%s\n' "$said" | head -1 | cut -d' ' -f1)" = "$version" ] \
    || { echo "runtime: Claude Code $version does not answer its version: $said" >&2; return 1; }
}

# The pnpm the console names, for every host that runs its guards: one source, console/package.json.
console_pnpm_version() {  # <console/package.json>
  local v
  v=$(sed -n 's/.*"packageManager": *"pnpm@\([0-9][0-9.]*\)".*/\1/p' "$1" 2>/dev/null)
  [ -n "$v" ] || { echo "runtime: $1 names no pnpm" >&2; return 1; }
  echo "$v"
}

# pnpm at <prefix>/bin/pnpm, installed with the Node at <node_prefix> as dev-tools.sh has always
# installed it: a host that holds the pin returns at once, and an install that did not answer the
# pin is refused rather than left to run the console's guards on another pnpm.
install_pnpm() {  # <prefix> <node_prefix> <version> [sha256 of its registry tarball]
  local prefix=$1 node=$2 version=$3 sha=${4:-} stage
  pnpm_answers() { [ "$(PATH="$node/bin:$PATH" "$1/bin/pnpm" --version 2>/dev/null)" = "$version" ]; }
  if [ -z "$sha" ]; then
    pnpm_answers "$prefix" && return
    PATH="$node/bin:$PATH" "$node/bin/npm" install --global --prefix "$prefix" "pnpm@$version" >/dev/null &&
      pnpm_answers "$prefix" || { echo "runtime: pnpm $version did not install" >&2; return 1; }
    return
  fi
  # With its digest, only an install recorded under that digest is reused. The tarball is fetched and
  # checked here, as install-runtime.sh does, and npm installs those bytes rather than what the registry
  # answers for the version (pnpm has no dependencies), beside the prefix: the prefix is replaced only
  # once npm and the installed pnpm have both answered.
  [ "$(cat "$prefix/.pnpm-sha256" 2>/dev/null)" = "$version $sha" ] && pnpm_answers "$prefix" && return
  fetch "https://registry.npmjs.org/pnpm/-/pnpm-$version.tgz" "$sha" "$TMP/pnpm-$version.tgz" || return
  stage=$prefix.new.$$
  rm -rf "$stage"
  PATH="$node/bin:$PATH" "$node/bin/npm" install --global --prefix "$stage" "$TMP/pnpm-$version.tgz" >/dev/null &&
    pnpm_answers "$stage" && printf '%s %s\n' "$version" "$sha" > "$stage/.pnpm-sha256" ||
    { rm -rf "$stage"; echo "runtime: pnpm $version did not install from its checked tarball" >&2; return 1; }
  rm -rf "$prefix" && mv "$stage" "$prefix"
}

# The tools a kept release pins, as "<name>-<version>" lines: the activation keeps the active release,
# the one before it and the most recent others, and a version one of them pins is what a rollback, or a
# launch or run started under it, runs. Only a full-sha directory is a release, as the activation names
# one: a hand deploy's staged <sha>.part is not. Nonzero when a kept release's pins cannot be read.
release_pins() {  # <releases dir>
  local r found="" pins k v
  for r in "$1"/*/; do
    printf '%s' "${r%/}" | grep -Eq '/[0-9a-f]{40}$' || continue
    pins=$(sed -nE 's/^(ZCODE|OPENCODE|DEVIN|AGY|GO|PG|CADDY|UV|JDK)_VERSION=([0-9][0-9.+-]*)$/\1 \2/p' "$r/host/runtime-tools.sh" 2>/dev/null) || return 1
    [ -n "$pins" ] || return 1
    found=1
    while read -r k v; do
      case $k in PG) k=postgresql ;; *) k=$(printf '%s' "$k" | tr '[:upper:]' '[:lower:]') ;; esac
      printf '%s-%s\n' "$k" "$v"
    done <<< "$pins"
  done
  [ -n "$found" ]
}

# The login's processes as one text, bounded: each running file, working directory, open file and
# mapped file by its real path, and each command line with the environment it was started with (ps),
# where the kernel shows it. Nonzero when either does not answer whole within the bound, with why as
# the output. Linux reads the first from /proc, the kernel's own table, so a host without lsof, a
# customer's included, needs none (#13419). macOS reads it with lsof, taken from where the system
# keeps it, never the PATH, which a launchd agent's can leave without /usr/sbin (#10662); -nP keeps
# a socket's name from waiting on DNS.
tools_census() {
  local lsof files procs rc d
  case $(uname -s) in
    Linux)
      files=$(proc_census "${TOOLS_PROC_ROOT:-/proc}" "${TOOLS_CENSUS_SECONDS:-30}") && rc=0 || rc=$?
      # An entry of the login's processes that could not be read is said as itself, not as a bare exit.
      [ "$rc" != 1 ] || { echo "proc could not be read: $files"; return 1; }
      census_leg proc "$rc" "$files" || return 1 ;;
    *)
      lsof=""
      for d in ${TOOLS_LSOF_DIRS:-/usr/sbin /usr/bin}; do
        [ -n "$lsof" ] && break
        [ -x "$d/lsof" ] && lsof=$d/lsof
      done
      [ -n "$lsof" ] || { echo "lsof was not found"; return 1; }
      files=$(perl -e 'alarm shift; exec @ARGV; exit 127' "${TOOLS_CENSUS_SECONDS:-30}" "$lsof" -nP -Fn 2>/dev/null) && rc=0 || rc=$?
      census_leg lsof "$rc" "$files" || return 1 ;;
  esac
  case $(uname -s) in
    Darwin) procs=$(perl -e 'alarm shift; exec @ARGV; exit 127' "${TOOLS_CENSUS_SECONDS:-30}" ps -axwwE -o command= 2>/dev/null) && rc=0 || rc=$? ;;
    *) procs=$(perl -e 'alarm shift; exec @ARGV; exit 127' "${TOOLS_CENSUS_SECONDS:-30}" ps axwwe -o command= 2>/dev/null) && rc=0 || rc=$? ;;
  esac
  census_leg ps "$rc" "$procs" || return 1
  printf '%s\n%s\n' "$files" "$procs"
}

# proc_census is the files leg of the census on Linux, read from <root> by one process, so a host
# with many needs no fork a file: for each of the login's processes its running file, working
# directory, open files and mapped files by real path, an n<path> a line, as lsof names them. Only
# the login's own processes are read: another login's are neither readable nor the prune's to judge.
# A process that ended while being read holds nothing now, and a descriptor closed meanwhile
# neither. One whose leader has ended can remain in its other threads with no exe or cwd link at the
# process's own entry: the census cannot tell what those threads hold, so that is the reading's own
# failure, not proof the process ended. One that is ending loses its exe link before its
# state says so, so a process without a link is read again until half the bound has passed. The census
# is what the kernel lets the login read, as lsof's is, which reads these same entries: a process under the login's uid that the kernel denies the
# login — a helper holding root's saved uid, as a session's sd-pam does for as long as it lasts, or
# one a confinement seals — is passed over, and how many are is said on stderr; what the kernel does
# let the login read of it is taken. Any other failure is the reading's own: exit 1 with the entry
# and its error, for a census that is not whole removes nothing. Past the bound it exits 142, as
# lsof's leg does. The mapped files are lsof's txt and mem: a tool's native addon, loaded and
# closed, is held by no descriptor.
proc_census() {  # <root> <seconds>
  perl -e '
    use strict;
    my ($root, $seconds) = @ARGV;
    my $uid = $>;
    $SIG{ALRM} = sub { exit 142 };
    alarm $seconds;
    my (@out, $why, $denied);
    my $settled_by = time + $seconds / 2;

    # 1 where a thread of the process lives, 0 where it is gone or every task is a zombie or dead,
    # and -1 where the kernel gives no answer: then the census cannot tell, and the reading fails
    # too. A zombie task entry is not a thread still holding a file.
    sub process_remains {
      my ($p) = @_;
      my $tasks;
      if (!opendir($tasks, qq{$p/task})) {
        return 0 if $!{ENOENT};
        return -1;
      }
      my @tasks = grep { /^[0-9]+$/ } readdir($tasks);
      closedir($tasks);
      foreach my $tid (@tasks) {
        my $status;
        if (!open($status, q{<}, qq{$p/task/$tid/status})) {
          next if $!{ENOENT};
          return -1;
        }
        $! = 0;
        my $state;
        while (my $line = <$status>) {
          if ($line =~ /^State:\s+(\S+)/) { $state = $1; last }
        }
        my $read_error = qq{$!};
        close($status);
        return -1 if $read_error || !defined $state;
        return 1 if $state ne q{Z} && $state ne q{X};
      }
      return 0;
    }

  PROC:
    foreach my $p (glob qq{$root/[0-9]*}) {
      my @st = lstat($p);
      next PROC unless @st && $st[4] == $uid;
      my $unreadable = 0;
      foreach my $link (qq{$p/exe}, qq{$p/cwd}) {
        my $to = readlink($link);
        if (!defined $to && $!{ENOENT}) {
          my $remains = process_remains($p);
          next PROC if $remains == 0;
          if ($remains > 0 && time < $settled_by) { select(undef, undef, undef, 0.05); redo }
          $why = $remains > 0
            ? qq{$link: no link, and the process remains}
            : qq{$link: no link, and whether the process remains could not be read};
          last PROC;
        }
        if (!defined $to && ($!{EACCES} || $!{EPERM})) { $unreadable = 1; next }
        if (!defined $to) { $why = qq{$link: $!}; last PROC }
        push @out, qq{n$to};
      }
      my $fd;
      if (opendir($fd, qq{$p/fd})) {
        foreach my $f (readdir($fd)) {
          next if $f eq q{.} || $f eq q{..};
          my $to = readlink(qq{$p/fd/$f});
          if (defined $to) { push @out, qq{n$to}; next }
          next if $!{ENOENT};
          if ($!{EACCES} || $!{EPERM}) { $unreadable = 1; next }
          $why = qq{$p/fd/$f: $!};
          last PROC;
        }
        closedir($fd);
      } elsif ($!{ENOENT}) {
        next PROC;
      } elsif ($!{EACCES} || $!{EPERM}) {
        $unreadable = 1;
      } else {
        $why = qq{$p/fd: $!};
        last PROC;
      }
      my $maps;
      if (open($maps, q{<}, qq{$p/maps})) {
        $! = 0;
        while (my $line = <$maps>) {
          my ($path) = $line =~ m{^\S+\s+\S+\s+\S+\s+\S+\s+\S+\s+(.*)$};
          next unless defined $path && $path !~ m{^\[};
          $path =~ s/\s+$//;
          push @out, qq{n$path};
        }
        if ($!) {
          my $error = qq{$!};
          close($maps);
          $why = qq{$p/maps: $error};
          last PROC;
        }
        close($maps);
      } elsif ($!{ENOENT}) {
        next PROC;
      } elsif ($!{EACCES} || $!{EPERM}) {
        $unreadable = 1;
      } else {
        $why = qq{$p/maps: $!};
        last PROC;
      }
      $denied++ if $unreadable;
    }
    if (defined $why) { print qq{$why\n}; exit 1 }
    print STDERR qq{agent-tools: passed over $denied processes of this login that the kernel would not let it read\n} if $denied;
    print join(qq{\n}, @out), qq{\n} if @out;
  ' "$1" "$2"
}

census_leg() {  # <command> <exit> <output>: says why a leg of the census is not whole
  case $2 in
    0) [ -n "$3" ] && return 0; echo "$1 answered nothing" ;;
    127) echo "$1 could not be run" ;;
    142) echo "$1 did not answer within ${TOOLS_CENSUS_SECONDS:-30} seconds" ;;
    *) echo "$1 exited $2" ;;
  esac
  return 1
}

TOOLS_SUPERSEDED_DAYS=7

names_path() {  # <dir>: stdin names dir or a path under it, ending at "/", ":", a space or the line's end
  awk -v d="$1" '{ s = $0; while ((i = index(s, d)) > 0) { c = substr(s, i + length(d), 1)
    if (c == "" || c == "/" || c == ":" || c == " ") { f = 1; exit }; s = substr(s, i + 1) } } END { exit !f }'
}

# Removes a tool version no kept release pins once it has gone unpinned for TOOLS_SUPERSEDED_DAYS,
# and only where the census finds no process of the login running from it, standing in it, holding a
# file in it open, or carrying it on a PATH it can read (#13010). Kept releases turn over within hours
# on a busy day, and a worker given a version through its PATH holds no file in it between commands:
# the days are its grace. When a version was first found unpinned is kept in <tools dir>/.superseded.
# A census or a release's pins that cannot be read removes nothing. Only "<family>-<digits, dots and
# dashes>" is judged: env, node and the kit are not. An install's stage that nothing uses goes too:
# only the tools step writes here, under its lock, so a stage standing at its end is one a killed or
# failed install left, never one being filled, and only this run's own build directory is kept.
# What the prune said of itself is kept in <tools dir>/.prune, for the machine's housekeeping
# reading to name (#13419).
prune_superseded_tools() {  # <tools dir> <releases dir>
  local tools keep census entry name kib now since ledger next
  tools=$(cd "$1" 2>/dev/null && pwd -P) || return 0
  now=${TOOLS_NOW:-$(date +%s)}
  if ! keep=$(release_pins "$2"); then
    prune_said "$tools" "$now" "could not run: a kept release's pins could not be read"
    echo "agent-tools: removed no superseded tool: a kept release's pins could not be read" >&2
    return 0
  fi
  if ! census=$(tools_census); then
    prune_said "$tools" "$now" "could not run: the process census could not be read: $census"
    echo "agent-tools: removed no superseded tool: the process census could not be read: $census" >&2
    return 0
  fi
  for entry in "$tools"/*.?????? "$tools"/.kit-*.??????; do
    [ -d "$entry" ] && [ ! -L "$entry" ] && [ ! "$entry" -ef "${TMP:-/nonexistent}" ] || continue
    name=${entry##*/}
    case ${name##*.} in *[!A-Za-z0-9]*) continue ;; esac
    # A tool's stage whose suffix came out all digits reads as a version, which the prune below judges.
    case ${name%.*} in
      build|.kit-?*) ;;
      zcode-[0-9]*|opencode-[0-9]*|devin-[0-9]*|agy-[0-9]*|go-[0-9]*|postgresql-[0-9]*|caddy-[0-9]*|uv-[0-9]*|jdk-[0-9]*)
        case ${name##*.} in *[A-Za-z]*) ;; *) continue ;; esac ;;
      *) continue ;;
    esac
    if printf '%s\n' "$census" | names_path "$entry"; then
      echo "agent-tools: kept $name: in use" >&2
      continue
    fi
    kib=$(du -sk "$entry" 2>/dev/null | cut -f1)
    rm -rf "$entry" && echo "agent-tools: removed $name ($((${kib:-0} / 1024)) MiB): a stage an install left" >&2
  done
  ledger=$tools/.superseded
  next=""
  for entry in "$tools"/zcode-* "$tools"/opencode-* "$tools"/devin-* "$tools"/agy-* "$tools"/go-* \
    "$tools"/postgresql-* "$tools"/caddy-* "$tools"/uv-* "$tools"/jdk-*; do
    [ -d "$entry" ] && [ ! -L "$entry" ] || continue
    name=${entry##*/}
    case ${name#*-} in [0-9]*) ;; *) continue ;; esac
    case ${name#*-} in *[!0-9.+-]*) continue ;; esac
    if printf '%s\n' "$keep" | grep -qxF "$name"; then continue; fi
    since=$(awk -v n="$name" '$1 == n { print $2; exit }' "$ledger" 2>/dev/null) || since=""
    case $since in ''|*[!0-9]*) since=$now ;; esac
    if [ $((now - since)) -lt $((TOOLS_SUPERSEDED_DAYS * 86400)) ]; then
      next="$next$name $since"$'\n'
      continue
    fi
    if printf '%s\n' "$census" | names_path "$entry"; then
      echo "agent-tools: kept $name: in use" >&2
      next="$next$name $since"$'\n'
      continue
    fi
    kib=$(du -sk "$entry" 2>/dev/null | cut -f1)
    if rm -rf "$entry"; then
      echo "agent-tools: removed $name ($((${kib:-0} / 1024)) MiB): no kept release has pinned it for $TOOLS_SUPERSEDED_DAYS days" >&2
    else
      next="$next$name $since"$'\n'
    fi
  done
  printf '%s' "$next" > "$ledger.new" && mv "$ledger.new" "$ledger"
  prune_said "$tools" "$now" "ran"
}

# prune_said keeps what the prune said of itself in <tools dir>/.prune, one line: when, and whether
# it ran or could not, with why. The same words go to the tools step's own log, which nothing reads;
# the machine's housekeeping reads this, so a full disk names its cause (#13419). One that cannot be
# written is said, and costs the prune nothing else.
prune_said() {  # <tools dir> <epoch> <words>
  { printf '%s %s\n' "$2" "$3" > "$1/.prune.new" && mv "$1/.prune.new" "$1/.prune"; } 2>/dev/null \
    || echo "agent-tools: what the prune said of itself could not be kept" >&2
}

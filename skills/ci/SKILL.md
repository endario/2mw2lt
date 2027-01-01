---
name: ci
description: Use when someone wants a repository's GitHub Actions jobs to run on their team's own CI hosts - check what stands, make a machine a CI host where none is, change runs-on, prove it, or go back.
---

# Move this repository's CI to the team's CI hosts

Supplied arguments: `$ARGUMENTS`.

Each job gets a fresh Ubuntu 24.04 VM of its own on one of the team's CI hosts, with Docker and a cache
that lasts between jobs. The repository's own change is its `runs-on` line. A layer, labels or sizes of
its own are each optional, and none is a step before the first job.

Some acts are a person's: the App's permission, the word of a machine's owner before it is set up, and one
sign-in for a machine that does not yet serve their team. Do the rest yourself, and tell them in one
line what to approve when you reach it.

## 1. Read what stands

From the repository, connected (`/2mw2lt:connect`; `/2mw2lt:install` first where it has no workspace):

```bash
gh api "repos/<owner/name>" --jq '.owner.type, .visibility'
gh api "orgs/<owner>/installations" --jq '.installations[]|select(.app_slug=="2mw2lt")|.permissions.organization_self_hosted_runners'
"${STEERING_PYTHON:-python3}" "${CLAUDE_PLUGIN_ROOT}/steering/enroll/rest.py" /ci/runners </dev/null
```

- **The owner is an `Organization`.** GitHub gives these runners to no personal account. Stop otherwise:
  moving the repository is the owner's decision.
- **The repository is private.** A public one gets no runner on a CI host, since anyone's fork could then run
  code on the team's machines.
- **The App's permission reads `write`.** Otherwise the organization's owner accepts it on GitHub, under
  the organization's settings, GitHub Apps, 2mw2lt. Where the call is refused, you are no owner of the
  organization: ask one to look.
- **A machine runs CI.** In the last answer, the pool whose `key` is `scale-set:linux` lists `hosts`. One
  with no `refused` takes a job now. Its `labels` are what `runs-on` asks for, `self-hosted` left out.

| `refused` | What it means |
|---|---|
| `ci-slot-busy`, `ci-host-busy`, `ci-host-memory` | The machine is full now. Jobs wait for it; nothing to fix |
| `ci-host-arch` | The workspace has layers, and none for this machine's processor: one is promoted for each (`ci.linux.layer`, and `ci.linux.layer.x86_64` beside it) |
| `ci-host-vm-small` | Under a size's pool (`scale-set:2mw2lt-8g`, `scale-set:2mw2lt-4c-8g`): the machine gives no VM that large. Raise its `ci.linux.memory_max` where it can hold one |
| `ci-host-cpus-few` | Under a size's pool (`scale-set:2mw2lt-8c-16g`): the machine gives no VM that many CPUs. Raise its `ci.linux.cpus_max` where it can hold one |
| `ci-host-not-own` | Under an `-own` pool: the machine is not the team's alone. Another owner recorded it, holds an open grant on it or logs in to it, or a member enrolled it |
| `ci-host-not-fast` | Under a `-fast` pool: the machine holds no speed reading that makes it fast, as the `-fast` row reads it |
| `ci-layer-fetching` | The machine is fetching the workspace's layer |
| `ci-not-hosted` | The machine hosts CI no more |
| `ci-slots-none` | Its owner set `ci.slots` (CI jobs at once) to 0, so no new runner is placed on it. Nothing to fix; setting the count back resumes |
| `host-unapproved` | A member enrolled it; the team's owner approves it in the console |
| `kit-missing`, `kit-access-denied`, `kit-unreachable` | Its CI kit; the machine's page in the console names the command |
| `host-disk-low` | Its disk is near full |

No such pool, or no host in it, means no machine runs CI for this team: go to step 2. Otherwise go to step 3.

## 2. Make a machine a CI host

A CI host runs CI for every workspace of a team it is enrolled in, so do this once for a team, never for
each repository. It needs the machine owner's word first: it makes system users there.

**A Mac:** [A fleet Mac, as its service user](../install/SKILL.md#a-fleet-mac-as-its-service-user),
one command.

**A Linux server already hosting CI for another team:** as root there, do only *Enrol it* below, with a
served root for this repository and `--team <this team's id>`. The kit and the slots are the machine's and are
shared: the other team's jobs and this one's wait for the same slots.

**A new Linux server.** These steps use Ubuntu 24.04 on x86_64 with `/dev/kvm`. Run them as root
over ssh, checking each step before the next.

1. **Packages and machine identity.** Add [GitHub CLI's apt repository](https://github.com/cli/cli/blob/trunk/docs/install_linux.md#debian)
   for a current `gh`. Install needs `gh auth status --json hosts` even with no GitHub login.
   Give the agent read access to the machine's `product_uuid` now and at each boot, before anyone
   approves enrolment. The rule makes it readable by every local user.

   ```bash
   apt-get update
   apt-get install -y qemu-system-x86 qemu-utils xfsprogs nftables git gh python3
   echo "z /sys/devices/virtual/dmi/id/product_uuid 0444 root root -" > /etc/tmpfiles.d/2mw2lt-product-uuid.conf
   systemd-tmpfiles --create /etc/tmpfiles.d/2mw2lt-product-uuid.conf
   ```

   nftables loads the kit's firewall, which keeps a job's VM off this server's loopback.
   A server whose `network.proxy`
   listens on its own loopback hosts no per-job VMs yet (#13767): ci-host's pulls and its VMs' proxy are
   fenced with them.
2. **The volume the VMs live on**, XFS so that a VM's disk is a clone and not a copy. Each job it runs
   at once is charged 40 GiB, its VM's disk and cache disk at full size, a running job's in full beside
   what its VM has already written, and placement keeps 5 % of the volume free (`host-disk-low`). Allow
   60 GiB a job and 40 more for the base image and layers: 100 GiB for one, 160 for two. Give it a disk of its own, or a file where the machine has none to spare:

   ```bash
   fallocate -l <size>G /var/lib/2mw2lt-ci.img && mkfs.xfs -m reflink=1 /var/lib/2mw2lt-ci.img
   mkdir -p /var/lib/2mw2lt-ci
   echo '/var/lib/2mw2lt-ci.img /var/lib/2mw2lt-ci xfs loop,nofail 0 0' >> /etc/fstab
   mount /var/lib/2mw2lt-ci
   ```
3. **The agent's login**, with no password and no key. No GitHub or model account goes on it.
   For a new login, choose a free UID and GID as `ci-setup` does for its own service user.
   A database container can run as 999 without appearing in the host's account records.
   Keep the chosen IDs clear of other workloads, including containers started later.

   ```bash
   free_id=$(python3 -I - <<'PY'
   import grp, pwd
   from pathlib import Path

   used = {g.gr_gid for g in grp.getgrall()}
   for user in pwd.getpwall():
       used.update((user.pw_uid, user.pw_gid))
   seen = False
   for pid in Path("/proc").iterdir():
       if not pid.name.isdecimal():
           continue
       try:
           lines = (pid / "status").read_bytes().splitlines()
       except (FileNotFoundError, ProcessLookupError):
           continue  # process exited
       fields = dict(line.split(b":", 1) for line in lines if b":" in line)
       for key in (b"Uid", b"Gid", b"Groups"):
           ids = fields.get(key, b"").split()
           if key not in fields or (key != b"Groups" and len(ids) != 4):
               raise SystemExit(f"Cannot read {key.decode()} from {pid}/status")
           used.update(map(int, ids))
       seen = True
   free = set(range(400, 500)) - used
   if not seen:
       raise SystemExit("No process credentials found under /proc")
   if not free:
       raise SystemExit("No free system ID in 400–499")
   print(min(free))
   PY
   ) &&
   groupadd --system --gid "$free_id" _2mw2lt &&
   useradd --system --uid "$free_id" --gid _2mw2lt --create-home --shell /bin/bash _2mw2lt &&
   chmod 700 ~_2mw2lt && loginctl enable-linger _2mw2lt &&
   systemctl start user@$(id -u _2mw2lt).service && ls -d /run/user/$(id -u _2mw2lt)
   ```
4. **Enrol it.** Install and its hooks need Python 3.12 or later. Ubuntu 24.04 supplies it.
   Where `python3` is older (3.10 on Ubuntu 22.04), install a newer Python for `_2mw2lt` first.
   For example, install 3.13 as `_2mw2lt` with
   [uv](https://docs.astral.sh/uv/guides/install-python/) and replace `/usr/bin/python3` below
   with the absolute path that `uv python find --managed-python 3.13` prints for that user.
   Install prints a page and a code. Give both to the team's owner, who approves in their own
   browser. Never open or approve it yourself.

   ```bash
   runuser -l _2mw2lt -c '
     set -e
     export XDG_RUNTIME_DIR=/run/user/$(id -u)
     export STEERING_PYTHON=/usr/bin/python3
     [ -d ~/plugin ] || git clone -q https://github.com/endario/2mw2lt ~/plugin
     git init -q ~/<owner>-<name>
     cd ~/<owner>-<name>
     [ "$(git remote get-url origin 2>/dev/null)" = "https://github.com/<owner/name>" ] ||
       git remote add origin https://github.com/<owner/name>
     "$STEERING_PYTHON" ~/plugin/steering/enroll/install.py . --team <team id>'
   ```

   It fetches no code of the repository's. A line saying `gh` is signed in to no account is expected here.
5. **The CI kit**, as root, then the agent again so that it joins the kit's group. The
   restart ends all that login runs, so do it only here, before the machine has its first job:

   ```bash
   ~_2mw2lt/.local/share/2mw2lt-agent/current/bin/linux-amd64/2mw2lt ci-setup _2mw2lt
   systemctl restart user@$(id -u _2mw2lt).service
   ```

   A machine that reaches the internet only through a proxy on its own loopback names that relay here,
   `ci-setup --relay <user>@127.0.0.1:<port> _2mw2lt`: the relay runs as a system user of its own on a
   privileged port, and the kit's firewall lets the kit reach it on that port
   (documentation/ci/team-mac-runners/loopback-relay.md). It is named at this install alone; changing it
   later is a removal and a fresh install.
6. **Turn it on.** These are the host's settings, set by the team's owner in the console or by the brain
   (the brain skill's host settings): `ci.slots`, `ci.linux.cpus` and `ci.linux.memory` to what the machine holds beside its
   other work, then `ci.kinds` to `linux`. A host that is to serve CI alone sets `capacity.max_workers` and
   `capacity.gate_host_limit` to 0 before that: with both at 0 and `ci.kinds` on, the machine is a CI-only
   host, and the seat and the Fleet raise nothing about a worker's or a judge's missing sign-in there.
   A host left taking workers or gate runs is no longer CI-only, and says what it cannot do as the machine it is.

Read step 1's last answer again until the machine stands there with no `refused`. It downloads the base
image first.

**To pause it** for upkeep, set `ci.slots` to 0. No new runner is placed on it and the running jobs finish. The
host reads draining, naming the runner it still runs, until the count is set back: no runner named means its jobs
have ended. Set it back to resume. An idle runner already placed may still take
a queued job. `ci.kinds` to `none` is not a pause: it ends a running job at once, its VM with it.

**To take it back:** run `~/.local/share/2mw2lt-agent/current/bin/linux-<arch>/2mw2lt hand-back` as `_2mw2lt`, the login the agent runs as. It places no
new runner, waits for the runners standing to end, and resets `ci.kinds` once the machine has left every workspace.
A runner already standing idle may still take a queued job meanwhile (documentation/ci/runner-one-click/hand-back.md
§3). Setting `ci.kinds` to `none` instead ends a running job at once, its VM with it. Then
`/var/lib/2mw2lt-ci/bin/2mw2lt ci-setup --remove _2mw2lt` as root, `install.py uninstall ~/<owner>-<name>` as `_2mw2lt`
for each served root, and last the login, the mount with its `fstab` line and the image.

## 3. Change the workflows

On a branch, as a pull request:

1. `runs-on: ubuntu-latest` becomes `runs-on: [self-hosted, Linux, 2mw2lt-linux]`, or the labels step 1 read.
   A workflow that asks for the legacy label, which the default no longer lists, moves to
   `2mw2lt-linux`; a workspace that set its own `ci.labels.linux` adds `2mw2lt-linux` to it first, so no job
   waits with no set to take it.
   A job that needs one processor asks for `runs-on: 2mw2lt-x64` or `runs-on: 2mw2lt-arm64`, with no other
   label beside it, and waits for a machine of that kind. Name one only where
   the job needs it: any other job takes whichever machine is free.
   Leave releases, deploys and anything holding a production secret where they are.
2. Keep the setup steps; they work as on GitHub's runners, `sudo apt-get install` included. A team whose
   CI hosts are both Macs and x86 servers runs a job that asks for `2mw2lt-linux` on either processor, so a step
   that downloads a binary picks it by `uname -m`.
3. Where a job runs actionlint, name the labels you use in `.github/actionlint.yaml`:

   ```yaml
   self-hosted-runner:
     labels: [2mw2lt-linux, 2mw2lt-x64, 2mw2lt-arm64]
   ```
4. A timer on someone's machine becomes a workflow with `on: schedule`. Turn the timer off only once a
   scheduled run has passed.
5. Download once what every job needs. A host may sit behind a metered line, and a job's VM starts empty but for the
   cache disk, which keeps Go's modules and builds, pnpm's store, `~/.cache`, `~/.npm`, the tool cache, Docker's
   images and the repository's last whole checkout between jobs.
   - Point a tool that caches elsewhere at a folder under `~/.cache`. OpenTofu downloads a provider again for each
     directory unless `TF_PLUGIN_CACHE_DIR` names a shared folder, and for a directory with no lock file unless
     `TF_PLUGIN_CACHE_MAY_BREAK_DEPENDENCY_LOCK_FILE=1` is set too.
   - A scheduled job that first asks whether there is anything to do checks out only the files that question reads
     (`sparse-checkout`).
   - Leave the other checkouts whole unless one still downloads much on its second run: a sparse one is not kept for the
     next job.
6. Secrets the tests need become the repository's Actions secrets. They are test-only: no deploy token
   and no production key.

A job has the CPUs and memory of `ci.linux.cpus` and `ci.linux.memory`. One that needs more names a
size instead, alone, from a fixed table:

| `runs-on` | The VM | A machine serves it when |
|---|---|---|
| `2mw2lt-8g` | at least 8 GiB, the machine's CPUs | its `ci.linux.memory` or `ci.linux.memory_max` reaches 8 |
| `2mw2lt-4c-8g`, `2mw2lt-8c-16g` | exactly 4 CPUs and 8 GiB, or 8 and 16 | its `ci.linux.cpus` or `ci.linux.cpus_max` reaches the CPUs, and its memory the GiB |
| `2mw2lt-4c-8g-own`, `2mw2lt-8c-16g-own` | as the size | as the size, and the machine is the team's alone. A job holding a write token names one of these |
| `2mw2lt-4c-8g-x64`, `2mw2lt-4c-8g-arm64`, `2mw2lt-8c-16g-x64`, `2mw2lt-8c-16g-arm64` | as the size, on that processor | as the size, and the machine is of that processor |
| `2mw2lt-8c-8g-x64` | exactly 8 CPUs and 8 GiB, on an x86_64 machine: for work that many processes share | its `ci.linux.cpus` or `ci.linux.cpus_max` reaches 8 and its memory 8 GiB, and the machine is x86_64 |
| `2mw2lt-4c-8g-fast`, `2mw2lt-8c-16g-fast` | as the size | as the size, and its speed reading is under two weeks old, its single-thread rate at least four fifths of the best the team's hosts read and its disk at least a quarter as quick as the best |
| `2mw2lt-4c-8g-clean` | as the size, with no cache disk: for a job that must read nothing an earlier job wrote | as the size |

Written beside other labels, a size matches nothing and waits. No workspace's labels may name a
`2mw2lt-` label but `2mw2lt-linux`, nor a hosted or fixed runner's label (`ubuntu-latest`, `pool-ci`,
`ci-host` and the like). No fixed runner may carry a `2mw2lt-` label either
(documentation/ci/team-mac-runners/the-ladder.md). Split one that starts many services at once into a matrix. Docker images stay in the cache between jobs; containers, volumes
and networks do not.

A cache disk belongs to one workspace. It is deleted, never handed to another, and every branch and every
repository of the workspace shares it. The clean label starts without it, so its jobs are slower and
download their Docker images each time. It hides nothing from the machine's owner, and any of the team's CI
hosts may serve it, one someone else runs included: a job holding a production secret must not use it.

### Jobs that start Supabase

Pin the job's Supabase CLI to v3.3.0 or later for the Kong connection limit fixes
([supabase/cli#7735](https://github.com/supabase/cli/pull/7735) and
[supabase/cli#7748](https://github.com/supabase/cli/pull/7748)). A REST health check can get
`unexpected status 502` from Kong even when PostgREST has started. The 502 alone doesn't tell you why.

Give the Actions step a deadline covering both attempts (for example, `timeout-minutes: 10`).
Use the same project as the CLI. In the project's `supabase/` directory, `config.json` or
`config.jsonc` takes precedence over `config.toml`. Below, `id` is the effective `project_id`
as the CLI sanitizes it for Docker container names.

1. Before running `supabase start`, watch for the project's Kong container in the background.
   As soon as it starts, save both streams of `docker logs --follow "supabase_kong_${id}"`.
   Capture them on each attempt because the CLI can remove Kong on failure.
2. When `supabase start` returns, stop the watcher and log capture. On failure, print the saved
   Kong logs with secrets redacted. Preserve the start command's exit status even if Kong never started.
3. Retry once only if the CLI reports `supabase_rest_${id} unexpected status 502` as the sole
   health check failure. Repeat the same `supabase start` command with the same working directory,
   environment and arguments, including any `--exclude` flags. Let the CLI wait for readiness
   on each attempt. Fail the step on any other error or a failed retry.

## 4. Prove it

1. Move one short job first. Its run shows the runner's name, and `/ci/runners` lists it under the
   machine's `recent`.
2. Move the rest and run the whole workflow twice. Judge the times by the second run: the first fills
   the cache.
3. Dispatch the scheduled workflow once by hand.
4. Compare with the old runner's result on the same commit, then merge by the repository's own rules.

Where a job waits, read `refused` before changing anything. One that names a processor waits for a machine of
that kind, and the pool `scale-set:linux-x64` or `scale-set:linux-arm64` lists the CI hosts of that kind. One under
`unmatched` asks for labels no set carries. A job that fails here and passed on a Mac usually assumes one: a Homebrew path, BSD
`sed` or `date`, a file name in the wrong case. Fix that in the repository. Where the runner itself is at
fault, tell the brain the run's link and the step.

**Going back** is the old `runs-on` line.

## 5. Where its jobs install much, a layer of its own

A layer is the base image with the repository's tools already on it, so no job installs them. It is built on GitHub's
hosted runners, in the plan's included time, and kept as a draft release, which
GitHub charges nothing for on any plan. Skip this where the setup steps are quick once the cache disk is warm.

1. On a branch, copy the four files:

   ```bash
   from="${CLAUDE_PLUGIN_ROOT}/skills/ci/layer"
   mkdir -p .2mw2lt/ci .github/workflows
   cp "$from/linux.sh" "$from/recipe.sh" .2mw2lt/ci/
   cp "$from/ci-layer.yml" "$from/ci-layer-arch.yml" .github/workflows/
   ```
2. Write the tools into `linux.sh`, at the versions the repository already pins. Name each file it reads from outside
   `.2mw2lt/ci` in `.2mw2lt/ci/inputs`, one a line, and again under `paths` in `ci-layer.yml`.
3. In `ci-layer.yml`, set the default branch, and leave out a processor none of the team's hosts has: the pools
   `scale-set:linux-x64` and `scale-set:linux-arm64` list them. Change nothing in `ci-layer-arch.yml`.
4. Merge it by the repository's own rules. The push builds the layer, and the run's summary states the value to promote.
   Where the organization allows only chosen actions, `actions/checkout` and `actions/cache` have to be among them.
5. Ask the brain to promote it: the value goes to the workspace's `ci.linux.layer`, or to `ci.linux.layer.x86_64` for an
   x86_64 layer beside an arm64 one. A host reads `ci-layer-fetching` until it holds the layer, and then starts jobs in it.

Keep the jobs' version checks. A job starts in the promoted layer whatever its own branch's `linux.sh` says, so a branch
that moves a version installs it itself until its layer is merged and promoted.

After an update of this plugin, compare `ci-layer-arch.yml` with the one here. Where they differ, the base or the builder
has moved: copy it again, merge, and have what it builds promoted. Once the base has moved, the hosts refuse a layer built
on the one before. 2mw2lt deletes old layers by itself, never one that is promoted or was just before.

Report the pull request, both runs with their times, and what you changed beyond `runs-on`.

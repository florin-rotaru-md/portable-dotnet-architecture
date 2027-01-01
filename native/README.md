# Native application provisioning

Ansible owns state **inside** the VMs: OS/packages, PostgreSQL, app slots, Nginx, cloudflared,
Alloy and optional Loki/Grafana. Proxmox hosts are covered by the [lab guide](../proxmox-lab/README.md).
The installed Waa/Fiscal applications, release procedure and current gaps are owned by
[platform operations](../../platform/docs/OPERATIONS.md).

## Inputs

Keep installation inventory outside this checkout. The committed examples define the supported inputs:

- [hosts.ini.example](infra/ansible/inventory/hosts.ini.example): host groups and connection settings.
- [main.yml.example](infra/ansible/inventory/group_vars/all/main.yml.example): applications and role options.
- [vault.yml.example](infra/ansible/inventory/group_vars/all/vault.yml.example): secret variable names.

On the control machine, prepare these files once; do not overwrite an existing installation inventory:

```bash
mkdir -p ~/app-inventory/group_vars/all
cd ~/src/portable-dotnet-architecture/native/infra/ansible
cp inventory/hosts.ini.example ~/app-inventory/hosts.ini
cp inventory/group_vars/all/main.yml.example ~/app-inventory/group_vars/all/main.yml
cp inventory/group_vars/all/vault.yml.example ~/app-inventory/group_vars/all/vault.yml
export ANSIBLE_INVENTORY=~/app-inventory/hosts.ini
```

Fill the host addresses, approved SSH identities, application list and secret values. Use an existing
administrative account for the initial bootstrap; subsequent runs use the configured `devops` account.
Confirm key-based access and sudo before hardening SSH. Vault encryption is optional in the tooling;
protect the inventory and recovery copy whether encrypted or plaintext. Never commit them.

| App input | Effect |
|---|---|
| `name`, `assembly`, `domain` | Runtime paths, .NET entry assembly and Nginx virtual host |
| `port_blue`, `port_green`, `drain_seconds` | Two loopback listeners and release overlap |
| `repo_url`, `repo_branch`, `project_path` | GitHub repository (`https://github.com/<owner>/<repository>.git`), branch and publish target |
| `appsettings_override` | Rendered app configuration; application-specific layering still applies |
| `use_cloudflared`, `cloudflared_version` | Tunnel installation and explicit connector version |
| `use_loki_grafana`, `monitoring_target` | Optional logging services and their destination VM |

Read the example/role defaults for all optional variables rather than copying a production inventory
from a runbook. Budget PostgreSQL connections for both app slots during release, with room for
backup/admin work. A storage or RAM change does not change that budget automatically.

## Apply or release

Run from `native/infra/ansible` with the reviewed inventory selected:

```bash
# Inspect host changes first; treat any diff output as potentially sensitive.
ansible-playbook playbooks/bootstrap.yml --check --limit app
# Apply reviewed role/inventory changes to that host group.
ansible-playbook playbooks/bootstrap.yml --limit app
# Release application source to a selected app: its branch's tip, or the one commit a release names.
ansible-playbook playbooks/deploy.yml -e app=myapp
ansible-playbook playbooks/deploy.yml -e app=myapp -e commit=<full hash>
#   A release of several apps names its commit once: a push made while it runs cannot then give
#   two of them different source.
```

Use `--ask-vault-pass` when the selected inventory is encrypted. A complete initial bootstrap can
deploy every configured app automatically; verify the `applications` list and dependency order first.

An application definition carries its config bundle, and Ansible prints a
loop's `item` with every `assert` result and with any item that fails; `loop_control.label` only
shortens the header line. The validation and deploy tasks therefore loop over application names
or positions and look the definition up in a task variable. Role tasks that still loop over
`native_apps` print the whole definition when an item fails, and `-v` prints it always: treat the
output of a failed or verbose run as a credential, and keep new loops off the definitions.
Application code release and host configuration apply are different operations. Pulling this repository
alone updates neither installed templates nor services. App migrations create/update application
schemas; Ansible installs/tunes PostgreSQL and creates `postgis` and `btree_gist` in `template1`,
so every new database starts with both.

## Runtime contract

`deploy.sh` first asserts local name resolution (below), then publishes into the idle slot, copies
the override into it, starts it, polls `/.well-known/ready`, validates/reloads Nginx, enables the
serving slot, drains, then stops/disables the old slot. Exactly one slot per app must be enabled
after release. A freshly provisioned app has no enabled slot before first publish. One `deploy.sh`
runs per app at a time (`runtime/deploy.lock`).

A changed override or env file takes the same path. The app role writes `config/` and `env/` and
ends with `deploy.sh --config-only`, which copies the live build into the idle slot and starts it
under the new files. A configuration the app refuses fails the run and leaves the serving slot as
it was; the change stays pending and the next run takes it up again. A slot's override is written
only while that slot is stopped: the hosts reload the file when it changes, so a copy written under
the serving process would reach users unchecked. `runtime/config-live.sha256` is the fingerprint of
the override and env files the serving slot was started with, and
`deploy.sh --config-only --check` says whether the files on disk differ from it.

```text
/opt/apps/<app>/
  build/                    source checkout
  slots/{blue,green}/        published code, the override it was started with, release-commit
  env/{common,blue,green}.env
  config/                   override and optional config bundle
  nginx/                    upstream templates
  runtime/active-slot
  runtime/config-live.sha256
  runtime/deploy-history.log
  scripts/                  deploy, rollback, health-check, switch-nginx, current-slot
/opt/apps/deploy-keys/      host-wide: a deploy key per repository, GitHub's host key, SSH options
/usr/local/sbin/ensure-local-domains   host-wide; rendered by the nginx role
/etc/systemd/system/ensure-local-domains.service   runs it at boot
```

On the app VM, later deploys can use `sudo -u devops /opt/apps/<app>/scripts/deploy.sh`.
`rollback.sh` switches to the other slot as it was last started: the previous build after a deploy,
the same build under its previous override after a configuration change. It does not undo schema
changes, and it clears the fingerprint, so the next run of the app role applies the inventory's
configuration again. It moves the traffic only once that slot answers the health check, then drains
and stops the slot it replaces and leaves the serving one alone enabled at boot. Once the traffic has
moved, `deploy.sh` and `rollback.sh` run to the end, even after Ctrl-C or a closed terminal. Use
the [release and rollback acceptance checks](../../platform/docs/OPERATIONS.md#release).

### Repository access

The app VM reads each repository over SSH with a GitHub deploy key of its own: read-only on
GitHub's side and valid for that one repository. `deploy.sh` uses it for every fetch, and the
inventory holds no repository credential.

```text
/opt/apps/deploy-keys/          0700, app user
  ssh_config                    every SSH option a fetch uses
  known_hosts                   GitHub's host key; a deploy refuses any other
  <owner>/<repository>          private half, 0600
  <owner>/<repository>.pub      public half, ending in "apps-deploy reads <owner>/<repository>"
```

The words that end the public half are a label, `app_deploy_key_name` and the repository. They are
not part of the key: GitHub takes the same key under any label. `github_ssh_host_key` and the label
are role defaults.

The private half, step by step:

1. **Generate it on the VM.** The app role does, as the app user, for every repository a `repo_url`
   names and only where the file is missing. `bootstrap.yml --limit app --tags deploy-key` runs
   that part of the role alone. By hand it is the same command:

   ```bash
   sudo -u devops ssh-keygen -q -t ed25519 -N "" \
     -C "apps-deploy reads <owner>/<repository>" -f /opt/apps/deploy-keys/<owner>/<repository>
   ```

2. **Leave it without a passphrase.** A deploy runs unattended. The file's mode and owner and the
   directory's mode are its protection: only the app user and root read it.
3. **Keep it on the VM.** It is not in the inventory or the vault, and no playbook reads, copies
   or prints it. Do not copy it to the control node, a workstation or another host: a second host
   generates a key of its own. Whatever copies the VM's disk carries the key with it — replication
   and image backups, protected as [Recovery](../proxmox-lab/RECOVERY.md#credentials) says.
4. **Check it.**

   ```bash
   # On the app VM. The private half reads -rw------- and belongs to the app user.
   sudo -u devops ls -l /opt/apps/deploy-keys/<owner>/
   # Prints the public half: the two files are a pair, and there is no passphrase.
   sudo -u devops ssh-keygen -y -P "" -f /opt/apps/deploy-keys/<owner>/<repository>
   # "Hi <owner>/<repository>!" — GitHub takes the key, for that repository.
   sudo -u devops ssh -F /opt/apps/deploy-keys/ssh_config \
     -i /opt/apps/deploy-keys/<owner>/<repository> -T git@github.com
   ```

5. **Replace it** when someone else may have read the VM's disk. Delete the key on GitHub first,
   which revokes it at once; then delete its two files on the VM, run the tag and add the key it
   prints.
6. **After a restore or a rebuild.** A VM restored from an image has its key back and needs
   nothing. A VM built from nothing generates new keys: its first bootstrap prints them and stops
   at the initial deploy until GitHub has them. Delete the keys of the VM it replaces on GitHub.

The public half: GitHub is given it once per key, at repository → Settings → Deploy keys → Add
deploy key, with "Allow write access" unchecked. The role reads each repository on every run and
prints the key of one it could not read, with the address to add it at. A deploy that cannot read
its repository stops before it touches a slot and prints the same key.

### Local name resolution

An app that a sibling addresses by name declares `resolve_locally: true`; today that is `fiscal`,
which both Waa APIs reach at `http://fiscal.waa.ro/`. Its domain must resolve to `127.0.0.1` on the
app VM. Otherwise the name resolves to Cloudflare. The Waa client then refuses to connect: it only
connects to loopback or private addresses and never follows a redirect
([wire contract](../../platform/docs/fiscal/ARCHITECTURE.md#wire-contract)). Invoicing waits as an
outage until the name resolves locally again. Before that client guard, the API key crossed a
plaintext hop to the edge and a POST followed the edge's 301 as a GET.

`/usr/local/sbin/ensure-local-domains` owns that block in `/etc/hosts`. It prints `written` or
`unchanged`, and it fails when the name still resolves elsewhere. The nginx role renders it and
runs it three ways:

- at every boot, through `ensure-local-domains.service`;
- on every bootstrap;
- from every `deploy.sh`, before building. A deploy stops when the script is missing; render it
  with `bootstrap.yml --tags nginx`.

The boot run exists because cloud-init regenerates `/etc/hosts` from its template at every boot.
`manage_etc_hosts: true` comes from Proxmox's NoCloud user-data. User-data outranks
`/etc/cloud/cloud.cfg.d/`, so a drop-in inside the VM cannot turn it off. Before the unit existed,
the 2026-10-09 package-update reboot dropped the block, and that went unnoticed until 2026-10-21.

The unit runs after cloud-init's init stage (`cloud-init-network.service`), which is where
`update_etc_hosts` rewrites the file. It runs before every app slot unit. It only orders and does
not block: a failed run leaves the slots to start and is in `journalctl -u ensure-local-domains -b`.

Alternatives that were not chosen:

- `manage_etc_hosts: false` in a custom Proxmox user-data (`qm set --cicustom`). It is a host-side
  change, lost when the cloud-init drive is regenerated.
- The block in `/etc/cloud/templates/hosts.debian.tmpl`. That keeps a second copy of the list.

## PostgreSQL major upgrade

`postgres_version` is the major the role installs and configures. The role never moves data
between majors: a new major is installed in place with `pg_upgradecluster`, and then the role is
reapplied with the new number. Examples below use `OLD=18`, `NEW=19` and VM 1022.

Before the window:

- The integration harness pins the new major
  ([`PostgresTestContainer.Image`](../../platform/Platform/tests/Platform.Testing/Databases/PostgresTestContainer.cs))
  and the container gate passes on it.
- Every extension in every database is at its installed library version. `pg_upgrade` copies the
  catalog unchanged, and the new major's PostGIS package must match the old library version
  (`ALTER EXTENSION postgis UPDATE` in each database, `pg_available_extensions` to compare).
- The target's release notes (*Migration to Version NEW*) list nothing this cluster uses.
- `pvesr status` on the owning node shows the VM's replication without failures.

The window. The applications are stopped from step 1 to step 7:

1. On the app VM, stop the serving slot of `api.waa.ro`, `api.waa.events`, `api.educa.ro`, then
   `fiscal` (`systemctl stop "$app-$(cat /opt/apps/$app/runtime/active-slot)"`).
2. On the database VM, install `postgresql-NEW` and `postgresql-NEW-postgis-3`. The package
   creates an empty `NEW/main` on 5433. Drop it: `pg_dropcluster --stop NEW main`.
3. Stop the old cluster with `pg_ctlcluster OLD main stop`, so the snapshot is consistent. On the
   node that owns the VM, take the snapshot: `qm snapshot 1022 pre-pgNEW`.
4. Upgrade with `pg_upgradecluster -v NEW -m upgrade OLD main`. Copy mode leaves the old data
   directory untouched. The new cluster takes 5432 and the old one moves to 5433 and stays down.
   The `analyze` hook in `/etc/postgresql-common/pg_upgradecluster.d` rebuilds planner statistics.
   The new `conf.d` stays empty, so the new cluster runs without tuning and WAL archiving until
   step 6. Write `manual` into `/etc/postgresql/OLD/main/start.conf`: if the old cluster started at
   boot, it would archive into the same WAL spool.
5. In each database, including `template1`, run `SELECT postgis_extensions_upgrade()`. Until then,
   `postgis_full_version()` reports that the procedures need an upgrade for the new major. Then run
   `ALTER EXTENSION … UPDATE` for every other extension. Since PostgreSQL 19,
   `pg_trgm` and text search classify characters with the database's locale provider. A database
   whose provider is not libc (`pg_database.datlocprovider` other than `c`) needs its `pg_trgm`
   and text-search indexes rebuilt (`REINDEX`). This cluster's databases all use libc.
6. On control, set `postgres_version: "NEW"` in `~/app-inventory/group_vars/all/main.yml` and in
   the workstation recipe. Then run `bootstrap.yml --check --limit postgres --tags postgres`,
   then the same command without `--check`. That run takes over the new cluster's `pg_hba.conf`,
   tuning, archiving and the `pg_verifybackup` path.
7. Start `fiscal` first, then the other slots. Check the readiness of each, as in
   [release](../../platform/docs/OPERATIONS.md#release).
8. On the database VM run `sudo -u postgres vacuumdb --all --analyze`. The new cluster starts with
   empty activity counters, so autovacuum does not know what the old one had pending. The pass
   blocks neither reads nor writes.
9. Restart the backup chain. WAL from the old cluster cannot replay onto the new one, so until a
   new base backup exists, point-in-time recovery stops at the upgrade. On the VM run
   `sudo -u postgres sh -c 'cd / && exec /opt/postgres/scripts/pg-basebackup.sh'`, and on the owning
   node run `pg-offsite --now`. Check the result as
   [Recovery](../proxmox-lab/RECOVERY.md#backup-provisioning-and-rebuild) describes, steps 3 and 4.

Rollback, until the cleanup below: stop the applications and run `qm rollback 1022 pre-pgNEW` on the
owning node. That loses every write since step 3. Then set the inventory back to the old version.

Cleanup, after acceptance: `pg_dropcluster OLD main`, `apt purge 'postgresql-OLD*'` and
`qm delsnapshot 1022 pre-pgNEW`.

## Tunnel and logs

cloudflared runs with automatic update disabled. A reviewed version change plus role apply restarts
the connector; assess the interruption and verify externally afterwards. No incoming Internet port
is needed when all public ingress uses the tunnel.

Nginx hands a request's body to the app as it arrives (`proxy_request_buffering off`), so what a person
uploads is never written to the host's disk on its way. Kestrel holds a slow sender to its own minimum rate.

Every site writes one Nginx access log, `/var/log/nginx/access.log`, in the `path_only` format of the
nginx role: the path of a request, never its query or its referrer, since a query can hold a
credential. A path can hold one too, so the segment after each prefix of
`nginx_capability_path_prefixes` (the role's defaults, one list for each product) is written as
`***`. A route that carries a credential in its path joins that list before the app serves it. The
error log and the tunnel's journal are not covered: a request that could not reach its slot, or a
tunnel that could not reach Nginx, is written there with its whole address.

A change of the format or of the lists is applied with `bootstrap.yml --limit app --tags nginx`, first
with `--check --diff`: it renders `/etc/nginx/conf.d/00-access-log.conf`, runs `nginx -t` and reloads
Nginx, without a restart. Lines already written keep what they have until `logrotate` drops them.

Loki/Grafana default to loopback. With dedicated monitoring, bind Loki to the intended interface and
allow ingress only from the app hosts. Alloy reads application log files and pushes to the configured
endpoint; verify received logs rather than only active services. Persistent data lives under
`/opt/monitoring`. Do not expose Grafana publicly without the intended access boundary.

# Infrastructure working rules

Start at [Proxmox](proxmox-lab/README.md) for hosts and [native](native/README.md) for VM provisioning.
Application operation is owned by [platform](../platform/docs/OPERATIONS.md); frontends are in
the sibling `ui` repository (`waa-src`, `educa-src`, `ticketing-src`).

- `native/infra/ansible` owns users, runtime, Nginx, PostgreSQL, deploy scripts and tunnel inside VMs.
- `proxmox-lab` owns hand-managed hosts, quorum, ZFS, HA, maintenance and recovery. Update the owning
  guide with host changes; distinguish repository targets from verified installed behavior.
- `perf` contains the load harness. `docker`, `k3s`, `k3s-proxmox` and `hyper-v` are alternatives.
- Inventory is outside Git: workstation `D:/git/production/ansible/inventory`, control `~/app-inventory`.
  Workstation files are heredoc recipes. `vault.yml` is plaintext; protect every copy as a credential.
- Reflect role/input changes in `native/example` and the corresponding alternative examples when
  applicable. Check them explicitly; they are maintained by hand.
- The native postgres role owns PostgreSQL configuration. Inspect runtime before declaring tuning,
  archiving or backup behavior active. Recovery acceptance is in [Recovery](proxmox-lab/RECOVERY.md).
- Use workspace-qualified source citations, for example `platform/docs/ARCHITECTURE.md#storage`
  or `ui/waa-src/cloudflare/README.md#public-media`. Use relative Markdown links in documents.
- A worktree or any other copy of a repository goes in `D:/git/wt-<name>/` and nowhere else in the
  workspace; inside it each repository keeps its folder name. Remove it when the work ends. See
  [working copies](../platform/docs/OPERATIONS.md#working-copies).
- Keep current procedures and constraints. Consolidate obsolete plans and update their source refs;
  do not add a second history or status tracker.

## General rules

These rules are the same in `platform`, `ui`, `portable-dotnet-architecture`, `educa-bank-tools`
and the user-level `~/.claude/CLAUDE.md`; change the five together.

### Preferences

- **Documents state the current decisions only.** Write decisions and rules as they stand now: no
  ADRs, rejected alternatives, "replaces the earlier decision", dated decisions or "no longer".
  Keep the reasons, phrased as product needs. Do not archive superseded material; ask before
  deleting files.
- **Clean design over compromise.** For a decision left open, adopt the standard, clean option (one
  name for one thing everywhere, the recommended practice), even when it renames a contract before
  launch. Ask only when the choice changes the product, not just the code.
- **Numeric limits are byte-derived.** New or touched limits, maximum lengths, caps and page sizes
  use 8, 16, 32, 64, 128, 256, 512, 1024… or round sums of them (320 = 256 + 64), usually rounding
  up. Keep backend, frontend and displayed values in sync. Do not change existing constants
  unasked; flag one that affects persisted data.
- **Lists are operated on the server.** A list read from an API takes its search, filters, order
  and page as request parameters, kept in the URL where the screen has one; the client shows what
  the server returned and does not filter, sort or count rows locally. A missing parameter is
  added to the API. A small closed option set delivered whole by configuration is not a list here.
- **Production defects are fixed now.** A defect found in production is fixed and released on its
  own, from a hotfix branch started at the commit running in production, with the gates run on
  that commit; it does not wait for the next release. Hardening, new features and text changes are
  not defects; they wait for the next release.
- **Gates run locally before every deploy.** GitHub Actions workflows are off, so nothing runs by
  itself: run the gates the change requires on what is deployed; a red gate stops the release
  (`platform/docs/OPERATIONS.md#release`).
- **Clean up after every task.** Remove what you created (verification worktrees, copies, cloned
  databases, scratch files, processes you started) when the task ends, and check it is gone. Do
  not leave it to the user; name, rather than delete, what another session owns.
- **No lawyer and no accountant.** The company's administrator signs legal and fiscal texts. For a
  point with legal or fiscal stakes, check the facts in the code and in official sources, and say
  what follows, on which conditions and where a risk remains, as your reading rather than legal
  advice. Show the administrator the text before writing it as signed. Never park a point for a
  lawyer or an accountant.

### Verification gates

To save tokens and time, plan verification gates (build, lint, typecheck, tests) strategically
instead of running them after every small edit:
- Batch cohesive edits into a complete logical unit before running a gate.
- Use fast, scoped checks mid-task only when feedback is genuinely needed; reserve full/heavy
  gates for clear milestones and final verification.
- On failure, fix all reported errors in one pass before re-running.
- Avoid redundant gate runs when nothing relevant changed, and state upfront in your plan when
  each gate will run.

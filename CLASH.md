# Tencent Container 1 Clash Console

This source package extends the existing Feishu command butler on Tencent container 1
(`icgsqq`, expected hostname `ws-icgsqq-0`). It does not manage other machines.
Operational access and rollout requirements remain in the canonical
`server-ops-docs/tencent/` documentation. This file describes the source contract.

## Deployment Verification (2026-12-02)

Manifest version 20 was delivered through the existing GitHub poller and all three
deployed Python files matched their manifest hashes. The butler restarted and
reconnected; new-api, cc-connect and Mihomo retained their original processes.
The runtime uses Python 3.11.1, PyYAML 6.0.2, and Mihomo v1.19.31.

- All 26 offline checks passed. The native Windows v1.19.34 smoke test also passed.
- The container's own v1.19.31 validated its merged production configuration.
- A bounded live probe covered 9 entries: 7 reachable, 2 unavailable or skipped.
- A disposable `.invalid` domain verified live save, edit, undo and deletion. The rule
  and its test history were removed; no test routing policy remains.
- The base subscription and cc-connect configuration hashes stayed unchanged, and all
  manually selected nodes were retained. Private state/configuration permissions passed.
- Feishu's CardKit API accepted the rule form, group form, home, groups, rules,
  connections and nodes cards. No chat messages were sent by the validation script.
- Real user clicks and mobile/desktop visual inspection remain an administrator check.

The previous bot and version marker are backed up under
`/workspace/.cache/clash-console-20261202/backup/`. Sanitized validation evidence is at
`/workspace/.cache/clash-console-20261202/verification.json`. This backup contains no
copied application credentials or subscription configuration. Local policy is initialized
empty and ready for the administrator's rules; native node-selection persistence is enabled.

## Mobile Layout Fix (Manifest 21)

The administrator's mobile screenshot showed truncated labels in three-column actions
and the narrow group sidebar. Clash action rows now use Feishu's native two-column
mobile wrapping (`flex_mode: bisect`); a single action stretches to the row width.
The home card's group action occupies its own full-width line, and node names remain
in the wrapping description with short selection buttons below them. Shared provider
and model card layouts are unaffected. Send `clash` again to obtain the revised card;
already-posted cards retain their original layout.

## User Commands

| Command | Result |
| --- | --- |
| `clash` or `clash status` | Proxy state and feature entry points |
| `clash groups` | All policy groups, with node/latency and edit actions |
| `clash nodes GROUP NAME` | Nodes in a group; names may contain spaces |
| `clash test GROUP NAME` | Test the first page of that group |
| `clash rules` | Custom rules, with add, edit, delete and ordering |
| `clash connections` | Current connection destinations, matched rules and chains |
| `clash undo` | Confirm undo of the latest configuration edit |
| `clash help` | Instructions in Chinese |
| `clash on` / `clash off` | Existing `tencent-proxy` switch workflow |

Each node page has **test this page**, refresh and pagination. Each page contains at
most 12 nodes. A test uses at most three concurrent requests, a 3-second core timeout,
and the fixed `https://www.gstatic.com/generate_204` destination. Results include their
time/source. Unreachable nodes are not displayed as zero latency. This is HTTP probe
latency from the container, not bandwidth or the user's local network latency.

Rules support `DOMAIN`, `DOMAIN-SUFFIX` and `DOMAIN-KEYWORD`. Targets are `DIRECT`,
`REJECT`, or an existing policy group. New rules take priority over subscription rules;
move them up/down when more-specific matches need priority. Matching requires Clash's
`rule` mode. Only traffic using this container's Clash is affected. Already-open
connections normally retain their previous route.

Group forms support `select`, `url-test`, `fallback`, and `load-balance`. Each form can
keep, add, remove, or replace members. Enter complete names, one per line; enter dynamic
subscriptions in the separate provider field. Add/remove permits large groups to be
edited in batches without copying the entire group into Feishu's 1,000-character field.
Existing filters and include-all settings remain in place. New automatic groups use a
300-second interval and `lazy: true`; load balancing defaults to consistent hashing.
Group names are not renamed in-place. Deleting an override of a subscription group
restores its original definition. Referenced custom groups cannot be removed.

The existing proxy on/off workflow restarts cc-connect and can interrupt its active
conversations. Rule/group edits use a Mihomo hot reload and do not invoke that workflow.

## Storage And Failure Behavior

The base `/workspace/clash/config.yaml` is read-only to this feature. No subscriptions,
node passwords, controller secrets or Feishu credentials belong in this repository.

| Runtime path | Purpose |
| --- | --- |
| `/workspace/clash/.butler/state.json` | Local rules/groups and up to ten prior policies |
| `/workspace/clash/.butler/effective.yaml` | Base plus local overrides; contains private node credentials |
| `/workspace/clash/.butler/candidate.yaml` | Temporary native-validation input, removed after each operation |
| `/workspace/clash/.butler/lock` | Cross-process mutation lock |
| `/workspace/clash/.butler/tmp/` | Temporary directory for the validation subprocess |

The directory is private (`0700`) and generated configuration/state files use `0600`.
Symbolic links and escapes from the Clash component directory are rejected. Every edit
carries a revision derived from both source configuration and persisted policy. Stale
cards, duplicate callbacks, and concurrent jobs cannot silently overwrite newer edits.

The application renders a candidate and runs `mihomo -t -d /workspace/clash -f ...`.
Only a successful validation permits an effective-file replacement and controller
reload. The state is committed after a successful reload. A failed reload or state
write restores the previous effective file and attempts to restore runtime settings.
Failure to confirm runtime rollback is reported explicitly. A running process with an
unresponsive controller is not treated as a normal stopped core.

Edits while the core is stopped are persisted and applied after it starts. Once local
state exists, a 30-second reconciliation loop notices subscription-file changes and
core restarts. Incompatible source updates leave the previous effective configuration
in place and expose a synchronization error on the home card. This is eventual
reapplication, not a guarantee that overrides are active during the first 30 seconds
after a restart. Native `profile.store-selected` retains manual node choices.

Undo restores the previous local policy, merged with the **current** base subscription.
It does not undo subscriptions, proxy on/off actions, or manual node selection.

All API requests bypass environment HTTP proxies, authenticate with the source
configuration's `secret`, and target the loopback controller. Authorization remains the
butler's existing `owner_open_id` check. Callback responses acknowledge immediately;
one bounded worker handles Clash operations and updates the originating card.
Connections show only the first 50 current destinations/rules/chains, not payloads.

## Local WireGuard Nodes And Card Updates (2026-12-06)

Clash button results use the message PATCH API to replace their original card.
Refresh, pagination, measurements, node selection and rule/group forms stay in
that message. The immediate callback returns a short toast. Text commands still
create an initial card; rule exports send a file attachment and update the source
card. A failed card PATCH is logged without creating a fallback message.
The callback owner gate, bounded executor and event deduplication are retained.

Administrators may keep independent WireGuard nodes in the root-owned 0600
`/workspace/clash/.butler/proxies.local.yaml` under its private 0700 directory.
The file contains only a `proxies` list, at most 32 WireGuard nodes and 256 KiB.
Node names must not collide with subscription nodes, groups or built-in targets.
The sidecar participates in the revision and is merged in memory; the original
subscription remains unchanged. Native mihomo validation runs before applying.
Domain-rule export does not include local node credentials.

WARP is added to `Default Proxy` as an available member without selecting it.
Each container owns a separate ordinary WARP device and private keys. Device
management metadata stays in `.butler/warp-device.json`, never in this repository.
Group undo removes the membership edit, not the device registration. Complete
removal must also delete the owned device and its private node configuration.
Local nodes depend on the running butler's ordinary 30-second reconciliation
after subscription changes or core starts.

## Rollout Contract

Before publishing the manifest, verify the actual container and component realpaths,
the running butler/source versions, loopback controller access, native Mihomo validation,
and `PYTHONPATH=/workspace/pylibs python3 -c 'import yaml, lark_oapi'`.
`PyYAML` 6.x is the additional dependency; install it into the established `/workspace/pylibs`
location with pip cache and temporary output explicitly inside an authorized workspace
directory. The dependency range is recorded in `requirements-clash.txt`; the bot does
not install dependencies automatically. Do not run a general service recovery to install
this feature.

Deploy `clash_manager.py`, `clash_cards.py`, and finally `feishu-bot.py` through the existing
`Eitan-S-23/cloudstudio-ops` manifest mechanism. List the dependencies before the bot so
the old downloader never activates a bot whose modules are absent. A single bot restart
is necessary to import the new code. Preserve a private backup of the live bot, manifest
version and relevant component state first. Do not restart new-api or cc-connect merely
to deploy the console. No runtime files are modified by importing the modules alone.

Post-deploy checks: verify hashes and bot/watchdog health; inspect a `clash` card and its
forms with the administrator; measure one page; use a disposable exact-domain rule for
save/edit/reorder/delete/undo checks; verify selected nodes and subscription-file hash
remain as intended. Do not claim live Feishu interaction verification from offline tests.

Rollback code deployment through the existing manifest channel. If disabling the policy
layer too, first hot-load the original base configuration, then stop reconciliation;
retain the private `.butler` directory until the administrator decides whether to keep it.

## Validation

Run from this repository:

    python -B tests/test_clash.py

The tests cover transactional failure recovery, source preservation, stale revisions,
subscription/restart reconciliation, groups and rule order, authenticated HTTP, bounded
measurements, form submissions, owner checks, and legacy command/callback compatibility.
Temporary output is restricted to `.cache/clash-tests/`.

Optional Windows native smoke test:

    python -B tests/verify_mihomo.py

It downloads the pinned official Mihomo v1.19.34 Windows asset into
`.cache/mihomo-validation/`, verifies its published SHA-256, and starts an isolated
loopback-only core with fake configuration. It checks native parsing, hot reload, all
four group types, three domain rule types, selected-node persistence, undo and source
merging. It stops its own process and removes the temporary configuration afterward;
the verified archive/executable remain in the ignored cache. This does not replace
validation against the container's actual Mihomo build.
# Unified Status and Mode Controls (2026-12-02)

The home card shares its renderer with Tencent container 2, Huawei and the local
bot: colored proxy state, Chinese mode, core/API status, agent attachment count,
colored on/off controls and mode buttons. Partial attachment and unavailable
controllers are distinct states. Opening the card never switches the proxy.

Use `/clash mode rule`, `/clash mode global` or `/clash mode direct`, or the mode
buttons. Changes use authenticated PATCH /configs and verify the live readback.
An unavailable core must be started first; switching mode does not start or stop
services, change agent environments, or close existing connections. GLOBAL node
selection uses the same membership/readback checks as other selectors.

Rule/group reloads preserve the current live mode. A core restart still uses its
startup configuration; mode buttons do not overwrite the subscription YAML.
The existing on/off helper retains its service/agent behavior. Deploy all three
manifest files together. No cc-connect program update is part of this change.

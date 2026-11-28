# Hermes WorkBuddy Connect

Brings **WorkBuddy** (China edition and WorkBuddy AI international edition) models, the
account pool, credits, daily check-in and the growth centre into
[Hermes Agent](https://hermes-agent.nousresearch.com/). After installing,
`--provider workbuddy` (or picking **WorkBuddy** in `/model`) reaches the models your
WorkBuddy desktop app is already signed into — no API key, no manual proxy, no second
plugin.

> Same role as [`dsh-connect-workbuddy`](https://github.com/dingminhua/dsh-connect-workbuddy)
> (a DeepSeek Harness plugin), redesigned for Hermes: **direct upstream access, an
> in-process shim**, **capability metadata that follows upstream**, and **accounts /
> credits / check-in exposed as agent tools**.

---

## Why there is no longer a bridge

WorkBuddy's gateway only accepts its own official clients, so an ordinary OpenAI adapter
cannot reach it. Early versions relied on
[`workbuddy2api`](https://pypi.org/project/workbuddy2api/) as an external process to do
the protocol rewriting; since v0.5.0 that is an **in-process shim** (`shim.py`) and the
external process layer is gone (commit `78b7f76`).

The path today:

```
Hermes provider ──▶ shim 127.0.0.1:8791 (inside the plugin process) ──▶ copilot.tencent.com / workbuddy.ai
```

`shim.py` does three things:

* **protocol surface** — OpenAI, Anthropic and Responses on one loopback port;
* **rewriting** — channel-check phrasing, the `off` reasoning tier, queue-code wording,
  and hoisting the real prompt last (see "The self-built chat channel" below);
* **hosting** — started automatically at session start; no `uv`, no pollution of the
  Hermes environment, and no second process to watch.

Accounts, check-in, balance and the growth centre are read straight from upstream by the
plugin itself (`upstream.py`), with no intermediary.

## Install

```bash
# 1) install the plugin (from git, or drop the repo into
#    $HERMES_HOME/plugins/hermes-workbuddy-connect)
hermes plugins install <owner>/hermes-workbuddy-connect

# 2) enable it
hermes plugins enable hermes-workbuddy-connect
```

On first load the plugin **automatically** writes its bundled provider half into
`$HERMES_HOME/plugins/model-providers/workbuddy/`, so a second install is not needed.

## Quick start

```bash
hermes workbuddy doctor          # port / accounts dir / shim health
hermes workbuddy start           # start the shim (reused if already running)
hermes workbuddy login           # device login (--backend global for WorkBuddy AI)
hermes workbuddy status          # accounts, credits, check-in, 429 settings
hermes workbuddy models glm      # models + context window + credit multiplier
hermes workbuddy models --vision kimi-k3-1=off   # turn off image input for one model

hermes chat -q "hello" --provider workbuddy -m deepseek-v4-flash
```

> Tools load with the session: **open a new session after installing or upgrading**
> (or run `hermes gateway restart`) to see the latest tools and arguments.

Signing in also works from the GUI: the status-bar chip or the WorkBuddy side panel.

## Desktop card (Hermes Desktop)

The plugin ships a **desktop half**: a credit chip on the right of the status bar plus a
WorkBuddy panel.

* **Status-bar chip**: `● WB 3,100` — the dot is login state (green = fine, yellow = not
  signed in, red = shim down). Clicking it opens the account pool (click a row to
  switch), today's check-in, the `429 auto-switch` / `daily auto check-in` switches, and a
  one-click service restart.
* **Panel**: account pool (member ticks / ordering / batch check-in / batch probe), model
  table (context / credit multiplier / image switch), growth centre, device identity and
  SDK settings.
* **Command palette**: `WorkBuddy: 今日签到`, `WorkBuddy: 重启服务`.
* **Settings ▸ Plugins ▸ WorkBuddy**: the same card.

Data goes through the plugin's own backend namespace
`/api/plugins/hermes-workbuddy-connect/` (`dashboard/plugin_api.py`); the renderer never
talks to the loopback shim directly — that avoids CORS and keeps every credential out of
the front end.

> The desktop plugin is scanned **only when you open Settings ▸ Plugins ▸ Manage
> plugins**, not at startup. Visit that page once after installing and flip the WorkBuddy
> switch; the backend routes still need an app restart to mount. Not using the desktop
> card breaks nothing in the CLI or the tools.

## Provided tools

| Tool | Purpose |
|---|---|
| `workbuddy_status` | shim health, active account, remaining check-in credits, 429 / auto-check-in switches |
| `workbuddy_models` | model catalog: context, max output, image/reasoning, **credit multiplier per call** |
| `workbuddy_accounts` | account pool list / switch account / read or patch settings |
| `workbuddy_checkin` | check-in state and streak; `action=checkin` performs it |
| `workbuddy_login` | start a device-login job, returns verification URL/code |
| `workbuddy_service` | local service `status / start / stop / restart` |
| `workbuddy_image` | text-to-image, returns a `MEDIA:` path |
| `workbuddy_video` | text-to-video / image-to-video; submits a job, polls, returns an mp4 |
| `workbuddy_probe` | availability probe: a real 25k-token input, reports recovery time when throttled |

`workbuddy_image` and `workbuddy_video` are **opt-in**: they spend credits, so they are
only registered when their switches (`image_tool` / `video_tool`) are on.

The CLI mirrors the tools:
`hermes workbuddy {status,models,accounts,checkin,login,doctor,pool,modelcfg,growth,shim,device,image,video,probe,roster,benefits,transfer,credentials,acl,gateway,diag}`.

## Feature comparison with `dsh-connect-workbuddy`

| Capability | dsh-connect-workbuddy | This plugin |
|---|---|---|
| Model access (CN / global) | ✅ | ✅ (one shim, two backends) |
| Per-model credit multiplier | ✅ | ✅ (`workbuddy_models`, refreshed from upstream `models_config.json`) |
| Multiple accounts / pool | ✅ | ✅ (`workbuddy_accounts` / panel, switchable) |
| 429 auto-switch | ✅ | ✅ (built into the shim, toggled via `workbuddy_accounts action=settings`) |
| Daily check-in | ✅ | ✅ (`workbuddy_checkin`, can be driven by cron) |
| Device login | ✅ (in-plugin flow) | ✅ (`workbuddy_login` + QR code in the panel) |
| Per-model image switch | ✅ | ✅ (`workbuddy_models action=vision` or `hermes workbuddy models --vision kimi-k3-1=off`, written to the provider's `overrides.json`) |
| Process hosting | ❌ (host app's job) | ✅ shim lives in the plugin process, started at session start |
| Protocol surface | OpenAI (host) | OpenAI + Anthropic + Responses |
| Needs DSH / the desktop app | Yes | No — credentials are managed here |
| Exit / cleanup | ✅ | ✅ `hermes workbuddy stop` (only stops a service it started) |

## Configuration (environment variables, all optional)

| Variable | Default | Meaning |
|---|---|---|
| `WORKBUDDY_SHIM_PORT` | `8791` | in-process shim port (the provider reads the same name to decide which port to call) |
| `WORKBUDDY_BASE_URL` | `http://127.0.0.1:8791/v1` | explicit provider upstream URL |
| `WORKBUDDY_STATE_DIR` | unset (falls back to `~/.workbuddy2api`) | **state root**: pool, settings, events, device salt, check-in records |
| `WORKBUDDY_ACCOUNTS_DIR` | `$WORKBUDDY_STATE_DIR/accounts`, else `~/.workbuddy2api/accounts` | account store (read path) |
| `WORKBUDDY_HOME` | `$HERMES_HOME/workbuddy` | second choice for `data_dir()`; `WORKBUDDY_STATE_DIR` overrides it |
| `WORKBUDDY_DEVICE_TOKEN_FILE` | empty (no file read) | explicit real-device token file; when unset the desktop app's SDK is used |
| `WORKBUDDY_DEVICE_SDK_ENABLED` | on | only an explicit `0/false/no` disables the SDK tier |
| `WORKBUDDY_TURING_SDK_DIR` | auto-detected | point at the WorkBuddy desktop app's `native/turing-sdk` directory |
| `WORKBUDDY2API_SRC` | `~/.workbuddy2api/src-wo2a` | optional local `workbuddy2api` checkout, used only to refresh model metadata |

The state directory ends up holding: `shim-token` (a per-install random secret),
`shim-settings.json`, `shim-events.jsonl` (request statistics, trimmed at 4000 lines /
512 KB), `pool-cn.json` / `pool-global.json`, `pool-hidden-{cn,global}.json`,
`plugin-settings.json`, `daily-done.json` / `daily-done.global.json`, and
`.workbuddy-device.json` (the device salt).

## Daily auto check-in

The check-in switch lives in the panel and in `shim-settings.json`
(`auto_checkin_enabled`):

```bash
hermes workbuddy accounts            # show current settings
hermes workbuddy pool checkin        # batch check-in (already-signed accounts skipped)
```

You can also hand it to Hermes cron and send the result anywhere:

```
Every day at 09:10: call workbuddy_checkin (action=checkin) and tell me the result
```

## Privacy and security

* The shim listens on `127.0.0.1` only **and** requires `Authorization: Bearer <shim-token>`
  (the token is generated per install into `shim-token` and compared with
  `secrets.compare_digest`). It also refuses cross-origin and DNS-rebinding requests.
* Credentials are kept by `credentials.py` in the account store — **never copied, never
  uploaded**. Export files contain live tokens and are `.gitignore`d.
* No telemetry; every network request stays between your machine and WorkBuddy upstream.

## Known limits

* No `uv` and no external process: the shim runs inside the plugin's own process.
* On an occasional upstream 502 (`SSL: UNEXPECTED_EOF_WHILE_READING`) the shim records the
  failure in `shim-events.jsonl`; `hermes workbuddy shim stats` summarises it.
* On Windows the shim runs windowless; its request log is
  `$WORKBUDDY_STATE_DIR/shim-events.jsonl`.

## License

MIT. Third-party components: see [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

## Credit accounting (important)

The numbers in the panel and the status bar are **not** the check-in campaign ledger:

| Shown | Source | Note |
|---|---|---|
| Remaining credits / all-account total | `POST https://www.codebuddy.cn/v2/billing/meter/get-user-resource` (the billing endpoint the desktop client uses) | sums every unexpired credit pack per account; `live_remaining` is what the WorkBuddy client displays |
| Check-in credits | the check-in endpoint's `total_credits` | the "Buddy 加油站" season ledger; +100 per check-in lands here and is not spent on calls |
| Expiring soon | the same billing endpoint, `ExpiredTime` within 3 days | only packs that have not expired; expired packs are not counted |

Credentials are read locally only (`auth.accessToken` in
`~/.workbuddy2api/accounts/account-*.json`), used for that one billing request, never
written to disk, never logged, never sent to the renderer.

## Account pool

The panel (status-bar chip or the WorkBuddy side panel) and Settings ▸ Plugins ▸
WorkBuddy both show the pool:

* **+ Add account** — pick CN/global → start login → an authorisation link appears (open
  or copy) → sign in in the browser → the plugin polls every 3 s (5-minute deadline) and
  collapses the dialog once the account lands.
* **Switch** — click an account row (`POST /accounts/activate`).
* **Remove** — the `×` at the end of a row, clicked twice to confirm (the first click
  turns it into `!`).
* **Cooldown length** — 30/60/120/300 seconds, written to `shim-settings.json`.
* **⏳ marker** — that account currently has a model in rate-limit cooldown (hover for the
  model name).

A signed-in account is not the same as an account you want to spend: membership is ticked
explicitly.

| Capability | Behaviour |
|---|---|
| Membership ticks | only ticked accounts take part in rotation; state lives in `pool-{region}.json` |
| Four orderings | available first / expiring first / highest credits / newest login |
| Batch check-in | **reads today's state first, sends no write for accounts already signed**; one failure does not abort the batch |
| Batch probe | really spends credits, so it only runs after you confirm |
| Hide, not delete | writes `pool-hidden-{region}.json` only; credential files are untouched and the desktop app's login is unaffected |
| Enterprise detection | non-empty `account.enterpriseId` → check-in and benefits are disabled (upstream answers `10001` for those members while read endpoints still list them as "unclaimed") |

```bash
hermes workbuddy pool                     # the whole pool
hermes workbuddy pool members --ids acct_1,acct_2
hermes workbuddy pool order --order expiring
hermes workbuddy pool checkin             # batch check-in (already-signed accounts skipped)
hermes workbuddy pool hide --ids acct_3   # hide only, credentials kept
hermes workbuddy pool suggest             # the current account is failing — which to switch to (advice only)
```

## Per-model settings

```bash
hermes workbuddy modelcfg show
hermes workbuddy modelcfg set --model glm-5.2 --set context_window=100000
hermes workbuddy modelcfg set --model kimi-k3-1 --set default_reasoning=high --set vision=false
hermes workbuddy modelcfg reset
```

Three hard rules:

1. **Image input is "verified / unverified"** — upstream's `supportsImages` is a platform
   declaration, not proof the model can see; an id with no evidence is treated as
   unverified rather than guessed.
2. **The default reasoning tier is the model's own middle tier**, not the weakest — turning
   thinking down by default is the opposite of spending a little to save a lot.
3. **The `off` tier is permanently forbidden for nine models** — upstream answers 400 /
   `11133` for them, and once `off` becomes a default tier it makes every `/compact` on
   that model fail too.

## Growth centre

Streak rewards and the "active today" heat wall are **once per account per day** facts, not
retryable jobs. So this only does two things: read the state accurately, and leave the
write to you.

```bash
hermes workbuddy growth status --upstream   # read-only: streak days, active today, which tier is claimable
hermes workbuddy growth redeem              # claim every available tier
hermes workbuddy growth activity            # light up today's activity (active accounts send no conversation at all)
```

### Three path prefixes disagree — do not "unify" them

| Domain | Path | Note |
|---|---|---|
| Check-in / billing | `/v2/billing/meter/*` | **must** carry `/v2` |
| Streak / redeem | `/activity/growth/streak`, `/activity/growth/redeem` | **must not** carry `/v2`, otherwise 404 |
| Heat wall | `/v2/activity/growth/heatmap` | this one **does** carry `/v2` |

All three were measured; each constant in `growth.py` has a comment pinning it.

### Redeem touches `available` only

Upstream's vocabulary is `locked` (streak not long enough) / `claimed` (already claimed
this round) / `available` (claimable now). Only `available` is claimed; claiming a `locked`
tier just earns a rejection, so re-running must be a no-op.

### "Active today" only counts the console ACP channel

Ordinary `/v2/chat/completions` bills as usual but does not move the heat wall (measured:
`is_active` stays `false`). Upstream only counts a turn in a **console ACP session**, in
four steps:

1. `POST /console/as/conversations/` → `data.{id, session:{link, token, sessionId}}`
2. `GET  /console/as/conversations/{id}/session` (when the first response carried no link/token)
3. `GET  {session.link}` (`Accept: text/event-stream`) → response header `acp-connection-id`
4. `POST {session.link}` JSON-RPC 2.0: `initialize`, then `session/prompt`

`activate()` rules:

- **Read the heat wall first.** If today is already active, no conversation is sent at all.
- After sending, poll 4×1.5 s to confirm. **If it cannot be confirmed it reports failed** —
  a successful request is never reported as lit.
- The model id is the first concrete model in **that account's region** catalog, skipping
  routing aliases like `auto` — hardcoding `deepseek-r1` exists in neither region.

### Why it does not run automatically

Lighting up "active today" sends one real conversation per account per day, and that spends
credits. So:

- the automatic switch is **off by default**; turning it on is explicit;
- the manual button / command is what runs it;
- completion is recorded on disk (`~/.workbuddy2api/daily-done.json`), so a re-run sends
  nothing;
- batches are isolated per row: one failing account does not affect the others.

## The self-built chat channel

Model requests go through our own loopback shim (`shim.py`, `127.0.0.1:8791`), with no
external forwarding process. **We have to own the request path**, otherwise none of the
following has anywhere to live:

| Capability | What it does | Switch |
|---|---|---|
| Channel-check rewriting | upstream `11128` treats "I am a model from vendor X" as another client introducing itself; whole lines matching that **shape** (not a word list) are dropped, while vendor names in the body are left alone | `channel_rewrite` (on by default) |
| `off` tier interception | nine models answer 400 / `11133` to `reasoning_effort: "off"` and drag `/compact` down with them; the field is removed from the request when it matches | always on |
| Queue-code wording | `6020/6021/6022` become "you are Nth in line / queue full / limit reached", with an explicit suggestion to switch models | always on |
| Real prompt last | the host's appended reminder block is moved before the user's own words, so the usage page's "request" column shows what you actually said | `keep_prompt_last` |
| Title-request routing | recognises the host's title template and routes it to a cheap model | `session_title` |
| Usage identity | declares `X-IDE-Name/Type` in request headers | `usage_identity` |

```bash
hermes workbuddy shim stats        # last 7 days: requests, 11128 count, rewrites, verdict
hermes workbuddy shim stats --days 30 --json
hermes workbuddy shim status                      # port, base_url, switches
hermes workbuddy shim settings --set channel_rewrite=false
hermes workbuddy shim start | stop
```

### Device identity

| Tier | Outbound header | Source |
|---|---|---|
| Real | `X-Device-Token` | a token file refreshed by the official client (`device.token_file` or `WORKBUDDY_DEVICE_TOKEN_FILE`), else the desktop app's SDK |
| Virtual | `X-Machine-ID` + `X-Session-ID` | first 36 chars of `sha256(namespace\0salt\0purpose\0uid)`, salt generated locally |
| None | — | unreadable salt / no uid / `device.enabled=false` |

The two tiers are **mutually exclusive**: when a real token is present the derived ids are
not added on top (sending both is self-evidently inconsistent). The salt is generated only
when the file does not exist; an existing but unreadable file is reported as `unreadable`
and headers stop — changing the salt changes the device, which is exactly the signal risk
control looks for.

```bash
hermes workbuddy device          # current tier, outbound headers, salt and token state
```

Security: bound to `127.0.0.1` only, and it requires `Authorization: Bearer <shim-token>` —
another local process that guesses the port still cannot spend your credits. The token is
read **on every call** on the provider side, so rotating it needs no restart.

### Why there is no automatic "continue" after 11128

Continuing is a patch on the symptom; rewriting is the cause. So measure first: `shim stats`
records each request's model, error code and how many lines were dropped, and states the
verdict — an `11128` count of zero means the rewriting already holds and no continue is
needed; a high share means **a phrasing pattern is missing** and the matching rule is what
should change.

```bash
hermes workbuddy shim stats
# last 7 days: 128 requests, 2 failures
# 11128 (channel check): 0
# verdict: rewriting already holds — no automatic continue needed
```

The provider's `base_url` points at the shim; the shim starts automatically at session
start (`enabled: false` disables it).

## Tools the agent can call directly

| Tool | Purpose |
|---|---|
| `workbuddy_status` / `workbuddy_accounts` / `workbuddy_checkin` / `workbuddy_login` / `workbuddy_service` | service health, account pool, check-in, device login, start/stop |
| `workbuddy_models` | model catalog + per-model image switch |
| `workbuddy_image` | text-to-image (CN region `hunyuan-image-alpha`, measured 6.57 credits per image), returns a `MEDIA:` path |
| `workbuddy_video` | text-to-video / image-to-video (`kling-video-v3`, `minimax-video-h3`); submits a job, polls, returns an mp4 |
| `workbuddy_probe` | availability probe: a real 25k-token input, reports recovery time when throttled |

CLI: `hermes workbuddy {status,models,accounts,checkin,login,doctor,pool,modelcfg,growth,shim,device,image,video,probe,roster,benefits,transfer,credentials,acl,gateway,diag}`.

## app channel vs CLI channel (why the panel has activity tabs)

`/v3/config` returns a different product configuration depending on the **channel the
User-Agent claims**: a CLI UA returns 35 models and no `modelPromotions`, while
`WorkBuddy/5.8.3 WorkBuddy/5.8.3 CLI/2.161.0` returns **58 models + 5 promotions + 1
subscription tier**. That is why activity tabs, the subscription tier and the real
multipliers all come from `upstream.py`'s app-channel read.

See [docs/DSH-PARITY.md](docs/DSH-PARITY.md) for the full parity record.

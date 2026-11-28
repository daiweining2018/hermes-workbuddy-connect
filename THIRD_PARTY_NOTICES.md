# Third-party notices

This plugin is MIT-licensed. It builds on the following third-party work.

## workbuddy2api — MIT, © Mayer

This plugin began as a supervisor for the `workbuddy2api` local bridge process, which
performed the protocol and request-header rewriting that lets standard OpenAI / Anthropic
/ Responses clients talk to WorkBuddy's gateway. Since v0.5.0 the plugin owns the request
path itself (`shim.py`, in-process) and no longer launches that process, so the code
carried over from it is described below.

* PyPI: <https://pypi.org/project/workbuddy2api/>
* Source: <https://github.com/mayer-gp/workbuddy2api>

Nothing from `workbuddy2api` is vendored as a dependency; it is only consulted at runtime,
when a local checkout exists, to refresh model metadata. Users remain bound by its MIT
license.

## `catalog.json` — derived from workbuddy2api's `models_config.json`

`catalog.json` is a filtered copy of the `models_config.json` shipped with
`workbuddy2api` (MIT, © Mayer): only the per-model metadata fields are kept
(`id`, `name`, `credits`, `maxInputTokens`, `maxOutputTokens`, `supportsImages`,
`supportsReasoning`, `supportsToolCall`, `onlyReasoning`, `disabledMultimodal`,
descriptions, tags, `isDefault`).

It is a seed only. At runtime the plugin prefers the `models_config.json` of an
installed `workbuddy2api` when one is present, so model metadata tracks the
bridge rather than this repository.

## `dsml.py` — ported from workbuddy2api's `dsml_parser.py` (MIT, © Mayer)

`dsml.py` recovers a tool call that the upstream wrote into `delta.content`
instead of `delta.tool_calls`. The scanner, the ignored-region handling
(markdown fences, code spans, CDATA, comments), the parameter parser and the
streaming buffer are a port of `src/codebuddy_proxy/dsml_parser.py` from
`workbuddy2api` (MIT, © Mayer) — same upstream, so the same edge cases.

The four gates that decide whether a recovered call may be emitted are taken
from `dsh-connect-workbuddy`'s `src/dsml-recovery.ts` (MIT, © Mayer), which is a
TypeScript port of the same file. See the module docstring for what each gate
protects.

## Model names and trademarks

WorkBuddy, CodeBuddy, DeepSeek, GLM, Kimi, Hunyuan, MiniMax and other model names
are trademarks of their respective owners. This plugin is an unofficial
integration: it is not affiliated with, endorsed by, or supported by WorkBuddy or
any model vendor. Use it with accounts you are entitled to use.

## dsh-connect-workbuddy — client card styles, copy and the Turing SDK worker

`desktop/ui/upstream-card.css` and `desktop/ui/upstream-composer.css` are copied
verbatim from `dsh-connect-workbuddy` (MIT, Copyright (c) 2026 LaoDing / dingminhua),
files `src/client/styles.ts` and `src/client/series-layout.ts`. Those in turn carry
`dsm-*` styles from `dsh-connect-trae` (MIT) and `dsh-subagent-default-model` (MIT).

`desktop/ui/upstream-locales.js` is likewise verbatim, from `src/client/locales.ts`
(same copyright and license): the wording is the product, so translating it by hand
would drift from the card it belongs to.

`native/turing-sdk/worker.cjs` is copied verbatim from `dsh-connect-workbuddy`'s
`native/turing-sdk/worker.cjs` (same copyright and license). It is the child process
that asks the WorkBuddy desktop app's Turing Shield SDK for a device token; `turing_sdk.py`
loads it from this repository, so it ships with the plugin rather than being fetched.

The CSS and the locale object are kept byte-identical on purpose: the card must look and
read the same in Hermes as in DSH, and hand-rewriting either would drift. The DOM
structure is our own port.

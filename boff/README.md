# cmon-monitor bundle

Everything a coding assistant needs to write a `cmon` monitor, packaged as a
[Bun Off](https://github.com/atom-sw/bun-off) bundle. Deploy it in the folder where you keep
the monitor: that folder need not be inside a `cmon` checkout.

```bash
uvx --from 'bun-off>=0.3.1' boff deploy https://github.com/bugcounting/cmon/boff --platform claude
```

Requires **Bun Off 0.3.1 or later**. 0.3.0 is the release that lets a skill ship the reference
documents and templates this one is built around, but it also copies anything else it finds in
the folder: run the templates' tests from a local checkout under 0.3.0 and the resulting
`__pycache__` deploys along with them. 0.3.1 skips build droppings.

Use `--platform opencode` or `--platform antigravity` instead, or repeat the flag for several
at once. To work from a local checkout, point at the folder:

```bash
boff deploy /path/to/cmon/boff --platform claude
```

## What it deploys

| Artifact | What it is |
|---|---|
| `cmon-monitor` skill | The workflow: load the contract, scope the monitor, lay out the folder, write the probe, `monitor.py`, the tests and the runbook, then verify. Ships `references/` (the distilled `MONITORS.md` contract and the house conventions) and `templates/` (a loadable four-file monitor to start from). |
| `cmon-monitor` rule | The invariants that are easy to break, loaded at all times rather than only when the skill activates: never import `cmon` from the probe, no side effects in `observe`, flat JSON-round-trippable state. |
| `/cmon-monitor` command | An explicit entry point on OpenCode. Claude Code invokes the skill directly, so the command is scoped `available_on: [opencode]`. |

Where each lands:

| Platform | Skill | Rule | Command |
|---|---|---|---|
| Claude Code | `.claude/skills/cmon-monitor/` | `.claude/rules/cmon-monitor.md` | — |
| OpenCode | `.opencode/skills/cmon-monitor/` | `.opencode/rules/cmon-monitor.md` | `.opencode/commands/cmon-monitor.md` |
| Antigravity CLI | `.agents/skills/cmon-monitor/` | inlined into `GEMINI.md` | — |

## Checking and removing it

```bash
boff check /path/to/cmon/boff --platform claude   # verify what is deployed
boff clean                                        # remove it again
```

`boff` tracks what it wrote in `.boff/state.json` and lists the deployed files in a
`# BEGIN boff-managed` block in `.gitignore`, so the monitor's own repository stays clean.

## Using the skill

Describe the monitor you want and let the assistant follow the skill:

> Write a monitor that alerts when the certificate on example.com is within 14 days of
> expiry, repeating daily, and clears when it is renewed.

The skill asks what it needs, starts from `templates/`, and finishes by running the probe's
tests, the probe standalone, and `cmon test`. It reports what it created and how it verified
it — do not accept a monitor without that evidence.

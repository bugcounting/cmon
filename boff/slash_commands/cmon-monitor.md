---
description: Write, test, and document a cmon monitor by following the cmon-monitor skill.
---

Write a cmon monitor. Load and follow the `cmon-monitor` skill, running its steps in order:
load the contract, scope the monitor, lay out the folder from the templates, write the probe,
`monitor.py`, the stdlib-only test script, and the install runbook, then verify by running the
probe's tests, the probe standalone, and `cmon test` where `cmon` is installed.

Ask before writing code if the request leaves open what the probe reads, which events warrant
a notification, or what the monitor must remember between polls.

What the monitor should watch: $ARGUMENTS

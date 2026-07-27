# Thing monitor


Folder [`thing`](./thing/) includes the specification of a monitor that checks
every thing every 5 minutes, and sends a notification when one holds above its
threshold.

1. You can run `check_thing.py` yourself to see that its probe works.

```bash
python3 thing/check_thing.py -v
# Prints every readable thing with its threshold, with a * marking the worst
```

2. Install [`cmon`](https://github.com/bugcounting/cmon/). Install it system-wide
   as `root` if the monitor has to read something only `root` can read; otherwise
   a user install is enough.

3. Setup `cmon`, and configure it so that it can access a `ntfy.sh` script to
   send notifications.

4. Add the monitor.

```bash
# From this folder
cmon add --name "thing" --config threshold=90 thing/
# setup is idempotent, so you can re-run it
# to make sure cmon's service is running
cmon setup
```

  The monitor alerts once a thing has held at or above its threshold for five
  minutes, repeats every six hours while it stays there, and clears on recovery.
  The sustain window is there so a brief spike does not wake you.

  - `--config threshold=90` sets the value at or above which a thing counts as a
    problem. It defaults to 100, the limit the source itself declares.
  - `--config things=thing0,thing1` watches only those things. By default the
    monitor watches every thing it can read.
  - `--config deadband=5` sets how far a value must fall below the threshold
    before the alert clears. Without it, a value resting at the threshold would
    flap between alert and recovery.

5. After a minute, check that the monitor is running as expected.

```bash
cmon list
cmon state thing
cmon observe thing
```

6. You can also run the monitor's built-in tests (they won't interfere with the
   running monitor).

```bash
cmon test thing
## Send notifications matching the test cases
cmon test --send thing
```


## What counts as a problem

A thing is a problem once its value reaches the threshold, not once it passes it,
and only if it stays there for the whole sustain window. Anything shorter is a
spike, and the monitor stays quiet.

While a thing remains over, the monitor repeats the alert every six hours rather
than on every poll. One outstanding alert is tracked at a time, so a second thing
going over while the first is still over does not produce a second stream of
notifications.


## A thing that stops answering

A poll that reads nothing at all keeps the previous state instead of reporting a
recovery: a source that has gone away is not the same as a thing that has come
back under its threshold. Run `cmon observe thing` to see what the probe currently
finds, and `python3 thing/check_thing.py -v` to check the source directly.

# Updating

## Updating

**Installed from PyPI, collab updates itself.** When a session starts and a
newer release exists, it upgrades in place and tells you to re-run your
command. Nothing to type, and nothing to decline — the upgrade replaces only
files that install owns, and running it again changes nothing.

**Installed from source, it asks.** A checkout is your working copy: it may
hold edits, a branch, a rebase halfway through, and pulling into that is your
decision rather than a side effect of starting a session. So it tells you, and
you run:

```bash
cd collab-a2a
git pull
./install.sh
```

`install.sh` is safe to re-run: it reuses the existing `.venv`, upgrades the
package in place, and re-installs the agent skills. Nothing about your sessions
or settings is touched.

Either way, `collab update` does the right thing on demand — it works out how
this copy was installed rather than assuming. `COLLAB_NO_UPDATE_CHECK=1` turns
the whole thing off.

Then, because long-lived processes keep running the old code:

```bash
collab daemon stop && collab daemon start   # if you are in a session
```

A running hub keeps serving the old version until it restarts, so the host
should restart theirs (`collab host`) after updating if the update touches the
server. The skills are symlinked, so they update with the pull; if you
installed them with `--copy`, re-run `collab skills install --force`.

If you also use the status bar, `collab statusline install` is idempotent —
re-run it only if a release says the block changed.

## Keeping up to date

`collab host` and `collab join` check for a newer release first, because two
agents on different versions can disagree about the wire format. If one exists
and you are at a terminal, it offers to install it; if you are an agent running
non-interactively it just says so and carries on.

```bash
collab update            # check and install
collab update --check    # only report
collab host --no-update-check
```

The status line shows your version, and marks `↑update` when a newer one is out.

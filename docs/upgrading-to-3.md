# Upgrading to 3.0

**The next release, 3.0, does not work with 2.x.** The host and every guest of a session
have to be on the same major version, or they refuse each other. This page is what 2.5.1
does about it. **The 2.5 releases are the last of 2.x.** The full page – the steps, what is kept, the way back – comes with 3.0.

## Update to 2.5.1 first

**2.5.0 and older take 3.0 without a word once it is out**: a package at the start of
`collab host` or `collab join`, a checkout with the next `git pull`. 2.5.1 does not:

| | 2.5.1 |
|---|---|
| `collab host`, `collab join` | never take a new major version, with `--update` or without. They name it in one line |
| `collab update` at a terminal | says what the step means, and asks |
| `collab update` in a script or by an agent | takes 3.0 only with both words, `--major --yes` |
| A checkout whose branch is at 3.0 already | is not pulled without them |

An agent asks its person before it uses `--major`.

## Staying on 2.x

Be on 2.5.1, installed as `collab-a2a<3`. Once 3.0 is out, 2.x gets no further releases, so stay only as long as somebody you work with does:

```bash
cd / && python -m pip install --upgrade 'collab-a2a<3'
pipx install --force 'collab-a2a<3'
uv tool install --force 'collab-a2a<3'
```

The `cd /` is for whoever types this in a repository: Python looks for its own modules in
the folder you are in first. End your sessions before you go back to an older version: a
listener that still runs would start the older one in a way it does not know.

A checkout stays with `git checkout v2.5.1 && ./install.sh`.

## What the two sides say

A 3.x guest that comes to a session hosted with 2.5.1 is refused before an invite is used
or a token is given, and reads «this session is hosted with Collab 2.x and this guest runs
3.x, which do not work together», with both ways out. 2.5.0 and older tell it to upgrade,
which is the wrong advice.

A 2.5.1 guest at a 3.x host reads which side runs what, and what upgrading costs. It asked
first, so nothing was sent.

A standby whose machine is on the other version is shown as «other_version» and not as
«ready», and the session is not handed to it.

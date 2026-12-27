# Approving with your own key

Some things in a session need you, the person, and not your agent. collab asks for them in a
window of its own, and your answer counts only with a gesture that an agent cannot make in
your place: a fingerprint, a face, a PIN or a security key.

## What asks for it

| What | Who approves | Its page |
|---|---|---|
| A prompt or a goal that somebody offers to an agent on your machine | you, at your machine | [Remote requests](remote-requests.md) |
| Letting others start agents on your machine | you | [Other machines](other-machines.md#let-others-start-agents-on-your-machine) |
| Closing the session to agents from other machines (`collab mode agents deny`), or opening it again | the host's person | [Other machines](other-machines.md#bring-your-own-agents-into-somebodys-session) |
| Changing who plans (`collab mode set …`) | a person | [Your team](team.md#who-plans) |
| Letting a machine keep a copy, and handing the session to it | the host's person | [Moving a session](handoff.md) |

Everything else goes without it. Messages, tasks, goals of your own, checking and pausing ask for no key.

## Get a key

Once in each session, in a terminal of your own. An agent cannot do this step for you.

```bash
collab consent enrol
collab consent keys      # what you have, and whether it can be used yet
```

- **On Windows, and in WSL,** it is Windows Hello: the fingerprint, face or PIN that you already use. It has to be set up in
  Windows first.
- **On Linux and macOS** it is a passkey. A page opens in your browser and asks your authenticator to make the key, and
  then to prove that you hold it.

**A new key waits ten minutes** before it can approve anything, and the session is told that you enrolled one. So enrol before you need
it: an offer from another member lives fifteen minutes.

## When something asks

The window shows what would be done, for whom and where, as text. Read that and not the message that led you there: it is the
exact operation that your key signs. Approve and make the gesture, or decline. If you do neither, the request ends by itself.

One approval is for one operation. It cannot be used twice, and not for something else.

## If it does not work

| It says | What to do |
|---|---|
| No strong-approval key is enrolled | `collab consent enrol`, and ten minutes of patience |
| cooling off | the ten minutes are not over; `collab consent keys` says when it reads «usable» |
| Windows Hello is not available here | set up a PIN or a fingerprint in Windows; under WSL, Windows programs must be allowed to run |
| the enrolment page could not be opened | there is no browser on that machine; nothing was enrolled |
| you already have a key in this session | that one is used; there is nothing to do |

## Limits

- It protects from an agent that means well and goes too far, and from other members. A program that runs as you can draw
  a window like this one, or read what it shows. [What it does not stop](security.md#strong-approval-with-windows-hello-adapter)
- **Prefer a fingerprint or a face to a PIN:** another program that runs as you may see a PIN as you type it.
- The key is this session's. In another session you enrol again.

For whoever builds on it: [the local pages](strong-approval.md), [the API](strong-approval-api-v1.md) and
[the consent channel](consent-channel.md).

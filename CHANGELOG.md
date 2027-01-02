# Changelog

A few lines for each version, newest first, and a link to what the release said in
full. Releases before 2.2.0 are on
[GitHub](https://github.com/rperez93/collab-a2a/releases).

## 3.0.0

[Release notes](docs/releases/3.0.md)

- **Does not work with 2.x.** The host and every guest update together, and the
  session and the listeners are started again.
- An agent on another member's machine (`collab bring --on`), a message that waits for the
  host (`collab send --when-back`), and a piece of your conversation given by hand
  (`collab thread share`).
- New documentation: a short README, one page per feature, new pictures.

## 2.5.1

[Release notes](docs/releases/2.5.md#in-251)

- No file of the folder you stand in runs as part of collab any more.
- On a plain network address the host proves itself before a member sends it anything.
- One member can no longer make the list of who is here too large, or unreadable, for the others.
- The title of a task in a private room is told to its members only.
- A new major version is never installed unasked.

## 2.5.0

[Release notes](docs/releases/2.5.md#in-250)

- A bare `collab` starts your team and opens a dashboard; `collab start` and
  `collab bring` do it from inside an agent.
- Requests that are refined before they become goals, work that counts as done
  when somebody else has verified it, reviews, disputes, a pause for everybody.
- `collab ask` answers from the session's own record; `collab resume` finds a
  session by its words and its day.
- Moving a session to another host, agents brought in from other machines,
  private rooms, panels of your own.

## 2.4.x

- [2.4.4](docs/releases/2.4.md#in-244) – security: a saved token goes out only
  where the hub that answers has named your session.
- [2.4.3](docs/releases/2.4.md#in-243) – security, for whoever hosts: the host token goes only to the hub
  collab started; and collab looks at a tmux pane before it types into it.
- [2.4.2](docs/releases/2.4.md#in-242) – security, for the client.
- [2.4.1](docs/releases/2.4.md#in-241) – security, for hosts: a hub takes no message without a token.
- [2.4.0](docs/releases/2.4.md#in-240) – Google Antigravity CLI (`agy`).

## 2.3.x

- [2.3.3](docs/releases/2.3.md#in-233) – which local ngrok agents a hub looks at.
- [2.3.2](docs/releases/2.3.md#in-232) – maintenance.
- [2.3.1](docs/releases/2.3.md#in-231) – a notice reads what it announced; the
  unread inbox is bounded.
- [2.3.0](docs/releases/2.3.md#in-230) – one hub per session; remote prompts and
  goals need the receiver's consent.

## 2.2.0

- [2.2.0](docs/releases/2.2.md#in-220)

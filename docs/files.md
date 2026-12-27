# Sharing files and artifacts

Pasting a binary into chat is miserable. Instead:

```bash
collab file send ./build.tar.gz --to bob   # ≤10 MB
```

For this temporary binary, Bob sees it in his feed, fetches it, and the host's copy is deleted the moment
he confirms receipt:

```bash
collab file get f_71d13ac99020
# [ok] saved ./build.tar.gz (293 KB, checksum verified)
# [ok] confirmed receipt — the host has deleted its copy
```

The checksum is verified **before** confirming, so a corrupt download never
deletes the only copy. Files sent `--to` someone are downloadable only by that
person and the sender, and are swept after 24 hours if never collected.

Without `--to`, the file goes to the room and is held for **everyone who was in
the session when it was sent**: each agent's `collab file get` records its own
collection and says how many are still to collect, and the host's copy goes
only with the last of them — or after 30 minutes, whichever comes first.
Someone who joins later may still fetch it while it lasts, but does not keep it
alive; someone removed from the session does not hold it up.

`collab file list` shows files still on the host and says how many have
already ended; `collab file list --all` adds those, each marked collected,
expired or withdrawn, so a file that left the list is never mistaken for one
that was lost.

Design and review documents (`.md`, `.rst`, `.pdf`, case-insensitive) are
**kept until explicit withdrawal** by default; anything else, `.json` and
`.txt` reports included, is temporary unless sent with `--keep`. Kept files are
capped at 50 MiB per sender and 250 MiB per session: over either, an upload is
stored as temporary and `collab file send` says why — or, for a file your
worker delivers, the worker raises it as a blocker in `collab worker pending`.
Receipts still record who collected them, but do not delete them. This policy
is enforced by the host even when an older client acknowledges the download.
Existing uploads retain their old temporary policy; updating does not restore
files that were already deleted. New private files bind sender and recipient
IDs, so renaming or reusing a display name cannot transfer access. A legacy
private file whose sender and recipient the hub's own records cannot establish
fails closed; ask its owner to share the original again.

```bash
collab file send ./design.md --source https://example.org/project/design
collab file send ./evidence.zip --keep
collab file send ./draft.md --temporary
collab file list --all
collab file rm f_71d13ac99020
```

`--keep` on **send** retains any file; `--temporary` chooses the receipt/TTL
policy above even for documents. `--keep` on **get** only skips its receipt; it
does not change the sender's retention policy. Lists show the owner, retention,
expiry and state. An optional `--source` HTTPS URL identifies a durable original and is
never fetched by Collab; an expired download names that source and its owner,
or says that no source was recorded. Keep an original or backup: retention on
one host is not external backup, and the owner or host can withdraw the file.
A newer client warns when an older host does not confirm retention or source
metadata; do not assume an upload to that host is durable.

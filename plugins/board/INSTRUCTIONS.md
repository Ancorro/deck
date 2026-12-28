## instructions
- Board: after each large step, update progress on the shared status card (kind="status", key="status-<repo>", title=repo name, <=30 words) unless stashed. Keep open leads in one separate note per project (kind="note", key="leads-<repo>", title="Leads · <repo>"). Send only new or changed lines. End each with a stable (#slug) and reuse it to update that lead. Prefix finished leads with [x] (keeping (#slug)) so the Board groups them under Finished. board_post returns the saved card with its id; never report a card as saved if the call errored or returned no id.

## tools
board_post: Post or update Board cards by key. Use status-<repo> for progress. Use leads-<repo> for one shared note of leads. Each line ending in (#slug) updates that lead and preserves other lines.
board_delete: Stash (soft-delete) a Board card by id.

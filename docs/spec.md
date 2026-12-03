# Deck spec

Draft, 2026-12-03. What Deck needs, stated before any feature or technology. The other docs describe what is built;
this one says what it is for.

Each need is marked **Stated** (the user said it; quote and date) or **Proposed** (inferred from the code and docs,
not yet confirmed by the user). A proposed need is a question, not a rule.

## Problem

A person runs coding agents that work for minutes to hours, on several computers they own. The agents need the person
now and then: to answer a question, approve an action, correct the direction, or read a result. The person is often
away from the computer the agent runs on, and often on a phone.

## Who it is for

- One person with two or more of their own computers, several agents running at once, across several projects.
- They supervise more than they type: they read, decide and redirect, often by voice.
- **Assumed:** Deck is built for its author first, and other people must also be able to install and use it
  (open decision 1).

## Needs

In order: each one depends on the ones above it.

1. **Work continues without the user.** An agent keeps running when every phone and browser is closed, when the
   network drops, and when Deck restarts. *Why:* a run lasts longer than the user's attention. **Proposed.**
2. **Only the user's devices get in.** Reaching Deck means reaching a shell, so it is closed by default, and getting
   in from outside the home network takes no account, no open port and no network setup. **Proposed.**
3. **All machines are one place.** One list of sessions across every machine, no main machine, shared state on each,
   and a chat can move between machines. **Stated** (2026-10-22: "like a tailnet thing, they can add machines").
4. **The user can tell what needs them.** One view, on any device, shows which agents are working, which wait on the
   user, and what finished. When the user is away, they are told. **Stated** (2026-10-31: "a dashboard view in
   deck... items posted by sessions"; 2026-11-03: "each session should update its project item on board").
5. **The user can act in one step.** Answer, approve, redirect or stop an agent from a phone, with choices as buttons
   instead of typed text. **Stated** (2026-11-15: "deck sessions with a qustions feature should use then presenting
   options or Yes/No").
6. **The user can see what the agent made, beside the chat.** Files, changes, documents and pages open next to the
   conversation that produced them. **Stated** (2026-11-14: "a 'code' tab, looks like review but with text editor").
7. **Agents know where they are and can report back.** Every agent starts with the user's standing rules and the
   device the user is on, and can post results and status where the user will see them. **Stated** (same quotes as
   need 4).
8. **Any agent works.** Deck does not depend on one vendor's agent, and adding another is a small change.
   **Proposed.**
9. **There is a way in when the chat is not enough.** A plain terminal on any machine, and that machine's screen
   where it is set up. **Proposed.**

## Constraints

- **Same on every client.** The phone app, a browser and the PC window show the same thing; nothing works in only
  one. **Stated** (2026-11-14: "make a deck native app again", with the browser still working).
- **Setup without command-line skill.** **Stated** (2026-11-08: "an easy way to new CLI users to log in, they are
  not used to cli").
- **Small.** Few dependencies and no build step for the page, so one person and their agents can maintain all of it.
  **Proposed.**

## Not needed

All **Proposed**.

- An editor that replaces the user's own. Deck shows work and allows small edits.
- An agent of its own. Deck runs other people's agents.
- A hosted service or accounts.
- Several people sharing one Deck.

## Built features with no clear need above

Questions, not removals. For each: which need does it serve, or what need is missing from this list?

- Script keys (one-tap commands and saved prompts).
- The shelf's saved replies and skill browser.
- Full Git actions in the page (stage, commit, pull request), beyond seeing changes.
- Plugins.
- Git worktrees and per-turn checkpoints.

## How to use this

A change or a UI draft names the need it serves. If it serves none, it is a question for the user before it is built.
When two needs conflict, the lower number wins unless an open decision below says otherwise.

## Open decisions

1. **Audience.** Is Deck for its author only, or for other people too? This decides whether an installer, code
   signing, an iOS app and first-run setup are needs.
2. **Phone or PC first.** When a layout cannot serve both well, which one wins?
3. **Editing in Deck.** Is changing code inside Deck a need, or only a convenience next to need 6?

AI-sourced: assisted by AI agents.

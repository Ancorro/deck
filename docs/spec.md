# Deck spec

Draft, 2026-12-03. What Deck needs, stated before any feature or technology. The other docs describe what is built;
this one says what it is for.

Every sentence below is tagged. **Stated** means the user said it, and the quote and date follow. **Proposed** means
it was inferred from the code and docs and the user has not confirmed it. A proposed need is a question, not a rule.

## Problem

A person runs coding agents that work for minutes to hours, on computers they own. The agents need the person now and
then: to answer a question, approve an action, correct the direction, or read a result. The person is often away from
the computer the agent runs on, and often on a phone. **Proposed.**

## Who it is for

**Proposed.** One person with one or more of their own computers and a phone, several agents running at once, across
several projects. They read, decide and redirect more than they type. Whether other people are also users is open
decision 1.

## Needs

Numbers are for reference. They are not a priority order.

1. **Only the user's devices get in.** Reaching Deck means reaching a shell, so it is closed by default, and getting
   in from outside the home network takes no account, no open port and no network setup. **Proposed.**
2. **Work continues without the user.** An agent keeps running when every phone and browser is closed, when the
   network drops, and when Deck restarts. **Proposed.**
3. **Machines join one network.**
   - **Stated:** machines can be added to one network (2026-10-22: "like a tailnet thing, they can add machines").
   - **Proposed:** one session list across all of them, no main machine, and a chat can move between machines.
     Today one machine at a time writes the shared state, in a ranked order.
4. **The user can tell what needs them.**
   - **Stated:** one board where sessions post items (2026-10-31: "a dashboard view in deck... items posted by
     sessions"), with one status item per project (2026-11-03: "each session should update its project item on
     board").
   - **Proposed:** the view shows which agents are working, which wait on the user and what finished; the user is
     told when away.
5. **The user can act in one step.**
   - **Stated:** a question shows its choices as buttons (2026-11-15: "deck sessions with a qustions feature should
     use then presenting options or Yes/No").
   - **Proposed:** answer, approve, redirect or stop from a phone, by touch or by voice.
6. **The user can see and edit what the agent made, beside the chat.**
   - **Stated:** a view with a text editor and the session's files (2026-11-14: "a 'code' tab, looks like review but
     with text editor").
   - **Proposed:** changes, documents and pages open the same way.
7. **Agents know where they are and can report back.**
   - **Stated:** sessions post to the board (quotes in need 4).
   - **Proposed:** every agent starts with the user's standing rules and the device the user is on.
8. **Skills are shared by every agent.** **Stated** (2026-11-01: "ensure deck has a skill system, dir").
9. **Any agent works.** Deck does not depend on one vendor's agent, and adding another is a small change.
   **Proposed.**
10. **There is a way in when the chat is not enough.** A plain terminal on any machine, and that machine's screen
    where it is set up. **Proposed.**
11. **One-tap commands and saved prompts.** **Proposed.** The user asked for changes to one such key on 2026-11-23
    and 2026-11-25, so they use them.

## Constraints

- **A PC has an app window.** **Stated** (2026-11-14: "make a deck native app again"). **Proposed:** the phone app,
  a browser and the PC window show the same thing, and nothing works in only one.
- **Agent sign-in without command-line skill.** **Stated** (2026-11-08: "an easy way to new CLI users to log in,
  they are not used to cli").
- **Small.** Few dependencies and no build step for the page, so one person and their agents can maintain all of it.
  **Proposed.**

## Not needed

All **Proposed**.

- An agent of its own. Deck runs other people's agents.
- A hosted service or accounts.
- Several people sharing one Deck.
- A full development environment. Deck has a text editor (need 6); how far it goes is open decision 3.

## Built features with no need above

Questions, not removals. For each: which need does it serve, or what need is missing from this list?

- Git actions in the page (stage, commit, pull request).
- Git worktrees and per-turn checkpoints.
- Plugins.
- Saved replies on the shelf.

## How to use this

A change or a UI draft names the need it serves. If it serves none, it is a question for the user before it is built.
A **Proposed** line carries no authority until the user confirms it.

## Open decisions

1. **Audience.** Is Deck for its author only, or for other people too? Two quotes point to other people
   (2026-10-22: "they can add machines"; 2026-11-08: "new CLI users... they are not used to cli"), and the repository
   is public. The answer decides whether an installer, code signing, an iOS app and first-run setup are needs.
2. **Phone or PC first.** When a layout cannot serve both well, which one wins?
3. **How far editing goes.** A text editor is stated. Are Git actions and pull requests inside Deck also needs?

AI-sourced: assisted by AI agents.

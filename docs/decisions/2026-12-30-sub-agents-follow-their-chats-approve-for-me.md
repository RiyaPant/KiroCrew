# Sub-agents follow their chat's Approve for me

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-30
Supersedes: 2026-12-28-a-sub-agent-asks-by-its-open-chats-own-mode-after-a-restart.md and 2026-12-28-a-sub-agent-of-a-sub-agent-asks-by-the-mode-of-the-open-chat-it-started-from.md (in part: only that under Approve for me a sub-agent's call shows a card whatever Kiro Agent says of it)

## Decision

A sub-agent follows its chat's Approve for me. Kiro Agent judges each of its calls. A call it judges safe runs without a card after every check of Kiro Crew. A call it is not sure of shows its card. A call it judges unsafe it refuses itself, without a card. Such a sub-agent also starts without a card, on every harness. On a harness other than Kiro Agent nothing judges a call yet, so a call that asks there shows its card.

What happens for each kind of sub-agent:

| Sub-agent | In a chat on Approve for me |
|---|---|
| One that a turn of the owner starts with `spawn_run`, and one that it starts in turn | Follows the mode |
| One that Kiro Agent runs itself inside the chat's turn | Followed the mode before this entry, and still does |
| One that a Bot's chat starts on a turn of the owner | Follows the mode; a start that a limit of the Bot holds still asks |
| One that a wake-up, another sub-agent's result, a dashboard card's reply, an app or a messaging channel starts | Asks as before |
| One under a scheduled job | Follows the job, never this mode |
| A step of a workflow, and one that a step starts | Asks as before |
| One that a gateway restart resumes, or that goes on with a conversation another session started | Asks for its calls |
| A worker of a conductor or of a Bot | Is a chat with a mode of its own; not changed |

The owner was asked about the refusal without a card and the start without a card. The owner was not asked about the table, which is how the pull request applies the decision, nor about these two rules in it:

- Another agent writes what a sub-agent is told, so Kiro Agent does not read it as the person's request. A call that it judges dangerous is refused there even when the person asked the chat for it. The chat can run that call itself. As in the chat, this is the judgement of a model, which can be wrong.
- Once the chat is off the mode, no later call runs on Kiro Agent's word. Its refusals end with the sub-agent's current turn.

## Why

- A user asked why a sub-agent does not take the Approve for me of the agent that started it, and wanted one mode for the main agent and all its sub-agents. The owner's words, 2026-12-30: "It is a miss. will follow up on this."
- Shown that the start card would go away on Kiro Agent only, the owner answered, 2026-12-30 (translated): "The other harnesses must match too."
- The person picked Approve for me so that they do not have to watch the chat. A sub-agent that waits for a card stops the work until they come back, and Trust, the only way around it, checks less than they want.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63046#issuecomment-8236635202 -- the owner's words, with the question they answer. An agent posted this record from the owner's account and says so in it; the owner did not write the comment. The quoted words reached this entry through that agent.
- https://github.com/kirodotdev/KiroCrew/issues/62995#issuecomment-8234998966 -- the first record of the same words, on the issue.
- https://github.com/kirodotdev/KiroCrew/pull/63039 -- the pull request that builds it.
- https://github.com/kirodotdev/KiroCrew/issues/62995 -- the request.
- https://github.com/kirodotdev/KiroCrew/issues/62776 -- the open request to judge calls on the other harnesses.

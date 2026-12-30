# Sub-agents follow their chat's Approve for me

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-30
Supersedes: 2026-12-28-a-sub-agent-asks-by-its-open-chats-own-mode-after-a-restart.md and 2026-12-28-a-sub-agent-of-a-sub-agent-asks-by-the-mode-of-the-open-chat-it-started-from.md (in part: only that under Approve for me a sub-agent's call shows a card whatever Kiro Agent says of it)

## Decision

A sub-agent follows its chat's Approve for me: Kiro Agent judges each of its calls as it judges the chat's own. A call it judges safe runs without a card after every check of Kiro Crew, a call it is not sure of shows its card, and a call it judges unsafe it refuses itself, without a card. Such a sub-agent also starts without a card, on every harness. On a harness other than Kiro Agent nothing judges a call yet, so a call that asks there shows its card.

How the pull request applies it, which the owner was not asked about: only a sub-agent that a turn Approve for me answers asked for follows it, so one that a scheduled job, a wake-up, another sub-agent's result, an app or a messaging channel started asks as before; a start that a Bot's limit or a missing backend guard holds still asks; once the chat is off the mode, no later call runs on Kiro Agent's word, and its refusals end with the sub-agent's current turn; and a sub-agent that a gateway restart resumes, or that goes on with a conversation another session started, asks for its calls.

## Why

- A user asked why a sub-agent does not take the Approve for me of the agent that started it, and wanted one mode for the main agent and all its sub-agents. The owner's words, 2026-12-30: "It is a miss. will follow up on this."
- Shown that the start card would go away on Kiro Agent only, the owner answered, 2026-12-30 (translated): "The other harnesses must match too."
- The person picked Approve for me so that they do not have to watch the chat. A sub-agent that waits for a card stops the work until they come back, and Trust, the only way around it, checks less than they want.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/62995#issuecomment-8234998966 -- the owner's words, with the question they answer. An agent posted this record from the owner's account and says so in it; the owner did not write the comment. The quoted words reached this entry through that agent.
- https://github.com/kirodotdev/KiroCrew/issues/62995 -- the request.
- https://github.com/kirodotdev/KiroCrew/issues/62776 -- the open request to judge calls on the other harnesses.

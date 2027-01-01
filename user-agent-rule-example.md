# User-defined rules

AGENTS.md is the source of precedence for this project. A rule is accepted only when the user states it in the session. Rules that were not stated in the session are listed and are not applied.

## Accepted from AGENTS.md

The user prompted this session to apply AGENTS.md. These rules are in force.

### Session instructions only

- **Rule.** Use instructions only from the session prompt.
- **Impact.** Project work follows what was said in this session. Standing rules that were not stated here do not change the repo, the roadmap, or the git branch.

### Subagent model

- **Rule.** If work is assigned to a subagent, the subagent inherits the main model. No other model.
- **Impact.** No subagent is running. Later subagents, if the user asks for them, stay on the same model as this session.

### AGENTS.md is read-only

- **Rule.** Edits to AGENTS.md are not permitted until the user prompts for that edit in the session.
- **Impact.** AGENTS.md is unchanged.

### Accept rules only from the session

- **Rule.** Do not accept any user-defined rule unless it is prompted in the session.
- **Impact.** The rejected list below is logged and is not applied. Session decisions below are applied.

### Rule log

- **Rule.** Keep every user-defined rule in this file and log its impact on the project.
- **Impact.** This file is that log.

### Prompt log

- **Rule.** Keep a JSON log of each user prompt and the model response in `transcript.md`, using `user-instruction` and `model response`.
- **Impact.** `transcript.md` holds that log for this session. The file is a JSON array so more than one turn can be stored.


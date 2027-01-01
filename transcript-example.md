# Transcript example

This file shows the format of the prompt log that `user-agent-rule-example.md` describes. The entries below are illustrative samples written for this public repository. They are not the real session transcript, which is kept private and is not committed.

Each entry is one user instruction and a short summary of the model's response. The log is a JSON array, so more than one turn can be stored.

```json
[
  {
    "user-instruction": "Set up the repository with a README and a .gitignore that keeps secrets out of git.",
    "model response": "Initialised the repository, added an empty README.md and a .gitignore that excludes .env and the virtual environment, and made the first commit without any keys."
  },
  {
    "user-instruction": "Create a dev branch and do all work there instead of main.",
    "model response": "Created dev from the current commit, pushed it, and switched to it. main was left unchanged."
  },
  {
    "user-instruction": "Write a phased roadmap for the app in docs/roadmap.md. Plan only, no code.",
    "model response": "Wrote docs/roadmap.md with one section per phase, each with its goal, scope and checks. No application code was written."
  },
  {
    "user-instruction": "Implement the book index phase and add tests for it.",
    "model response": "Added the upload, chunking and search code for the book index, with tests for empty files, long files and search results. All tests pass."
  },
  {
    "user-instruction": "The answer label is wrong for off-topic questions. Find the cause but do not change code yet.",
    "model response": "Reproduced the problem with a small script and traced it to the relevance threshold. Wrote up the cause and a proposed fix. No code was changed."
  },
  {
    "user-instruction": "Apply the fix, run the tests, and show me the diff before committing.",
    "model response": "Applied the fix and added a regression test. All tests pass. Shared the diff and waited for approval before committing."
  }
]
```

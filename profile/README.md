## Untern

Untern is an independent applied AI lab. We study how AI can change the way people work, from reviewing documents
to deciding when a voice assistant should ask for clarification. We build prototypes, test where they fail and
share selected code, models and findings.

The "Un" in Untern carries two meanings: unlimited, no ceiling on what the work can reach; and "no", no to the
limits others accept. Our work starts there: we question a limit people have learned to accept, then test whether
AI can move it.

### Work you can check

**When should a voice assistant ask?** Two speech recognizers can disagree about a name. In
[Fusion-in-Thought](https://github.com/UnternAI/ZAIC2026-LifeMate), Team TrustedAI built an assistant that checks
both transcripts against the conversation and the phone's tools, then decides whether to act, look something up or
ask the user.

- Result: Team TrustedAI, Untern's three co-founders and its lead engineer, won first place in the LifeMate track
  at Zalo AI Challenge 2026. The final system scored 82.76 on the public leaderboard with cached ASR transcripts.
- Run it: the code is public in
  [UnternAI/ZAIC2026-LifeMate](https://github.com/UnternAI/ZAIC2026-LifeMate#quick-start).
  `python -m unittest discover -s tests` runs its CPU unit tests without models, tokens or competition data.
- Weights: the two speech recognizers and the agent's LoRA adapter are on
  [Hugging Face](https://huggingface.co/UnternAI).
- Limits: the competition data and tools are not included, so the leaderboard score cannot be re-run from the
  repository.

### Collaborate with us

We welcome collaborators who bring a real problem and a way to tell whether a change helps. What would you like to
change about the way you work? Write to [contacts@untern.ai](mailto:contacts@untern.ai) and tell us how it works
today and what a better result would look like.

### Links

- Website: [untern.ai](https://untern.ai)
- Contact: [contacts@untern.ai](mailto:contacts@untern.ai)
- Security: report a vulnerability privately, never in a public issue. See the
  [security policy](https://github.com/UnternAI/.github/blob/HEAD/SECURITY.md).
- Community: [Code of Conduct](https://github.com/UnternAI/.github/blob/HEAD/CODE_OF_CONDUCT.md) ·
  [Contributing](https://github.com/UnternAI/.github/blob/HEAD/CONTRIBUTING.md) ·
  [Support](https://github.com/UnternAI/.github/blob/HEAD/SUPPORT.md)

Most of our repositories are private.

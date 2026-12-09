# Research repository instructions

- Read README.md and knowledge/notes.md. Read knowledge/protocol.md when it exists; it is the single source of truth for research rules and parameters.
- Do not invent protocol parameters or change a frozen protocol without documenting and reviewing the change.
- Keep dataset generation scripts in source/data/ and generated data in datasets/. Never commit datasets or large run artifacts.
- Keep extraction, splitting and preprocessing separate. Share training and evaluation components across models where feasible.
- Keep test results closed until both authors approve the protocol gate. Follow the one-topic-per-PR and independent-review rules in README.md.

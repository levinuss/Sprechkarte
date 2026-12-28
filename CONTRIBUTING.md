# Contributing to Sprechkarte

Start a feature branch from current main. Push only the feature branch and
open a GitHub pull request describing the behavior, risks and test results.
Every change requires manual human review and a manual human merge.
A sole maintainer can inspect the diff and checks, record that review in
the PR and merge it personally. Agents must never merge or enable auto-merge.
This is a project rule. It does not require a second GitHub account.

Use signed English Conventional Commits, for example
`fix: respect question autoplay on One-by-One cards`. Use a lowercase
imperative summary unless a proper noun or identifier comes first. Aim for
50 characters and keep the subject within 72. Omit the final period.
Group one behavior with its tests and documentation. Explain non-obvious
motivation in a short body. Verify each signature with `git verify-commit HEAD`.
Codex must include `Assisted-by: Codex:<actual-model-id>`.

Use only synthetic cards and temporary test directories. Stage files by
name. Do not include private data, machine-specific paths, credentials,
model weights or local study audio in the repository or build artifacts.

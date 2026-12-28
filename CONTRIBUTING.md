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

## Checks and releases

Run these checks at the project root using Python 3.12 with NumPy and
FFmpeg on PATH. The Anki step uses a separate Python 3.13 environment
with `aqt[qt]==25.9.4`.

```sh
python -m unittest tests/test_speech.py tests/test_spelling.py tests/test_tempo.py tests/model_test.py tests/installer_onnx_test.py tests/updates_test.py
python build.py
python tests/check_package.py
# In the Anki environment
python tests/ankiweb_install.py
```

Branch pushes and PRs check speech, tempo, installer behavior, updates
and the exact package contents. PRs also install both packages in both
orders using Anki's add-on manager in temporary folders. Update the
package allowlist when intentionally changing the shipped files.

On macOS, `python tests/voice_check.py --evaluate` installs the runtime
and model in temporary storage and generates synthetic WAVs in
`voice-report/`. The monthly, manual and version-tag runs check the
normalized text, audio format, duration and signal level. Listen to the
seven-day pronunciation artifact against its report to judge pronunciation.
A passing signal check cannot detect every omitted word.

After manual merge, a maintainer can tag the reviewed commit with a
version such as `v0.2.0-beta.3`. Wait for the release job and download
the final `Sprechkarte-<commit SHA>` artifact. Verify SHA256SUMS before
publishing. Use Sprechkarte.ankiaddon for manual installs and only
Sprechkarte-AnkiWeb.ankiaddon to update the existing listing (670376876).
Both release publication and AnkiWeb updates are manual.

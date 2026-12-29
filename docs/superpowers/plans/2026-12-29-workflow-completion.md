# Complete the Six Workflow Improvements

> Execute inline using executing-plans and verification-before-completion. The user's “开始吧” covers implementation of all six suggestions. Commit, push, merge and release remain separate actions.

**Goal:** Finish playback/correction, incremental JSON archives, local favorites/tags/notes and Windows CI, keeping the two completed voice improvements.

**Architecture:** Revalidate existing worker-issued row tokens for message actions. Store annotations in account/source-scoped SQLite; corrected voice text overlays the existing audio cache while retaining each model's original. Merge complete selected ranges into an atomic, app-owned JSON archive by stable physical identity, including late arrivals. Reuse WinUI dialogs, pickers and the existing serial worker.

**Tech Stack:** Python unittest/sqlite3; WinUI/.NET 10/xUnit; GitHub Actions Windows runners.

## 1. Close existing candidate

- [x] Copy final fixture UI evidence, run packaged model-picker acceptance and write snapshot-bound `acceptance.json`/`acceptance.md` beside candidate 02. Python 508 and Native 769 are historical evidence for that snapshot, not for the additions below.

## 2. Voice playback and correction

Files: `wechat_memory/message_workspace.py`, `worker.py`, `wechat4_source.py`, vendor `voice.py`, Native `MainViewModel.Workspace.cs`, `MainWindow.Workspace.cs` and XAML.

- [x] Test distinct duplicate public IDs, source changes, correction/reset without model loading, original model cache retention, and malformed/oversized input.
- [x] Resolve `context.ai_scopes.resolve_row(rowToken, source, sourceSessionId)` and revalidate the physical row before any action. Prepare WAV only on explicit playback; return a worker-owned token/path; release on dialog close and source change.
- [x] `cache.set_correction(fingerprint, text)` writes a separate atomic overlay; `None` restores original. Existing cache revision invalidates searches/AI. No transcription or model download is implied.
- [x] Add in-app play/pause/seek controls and a correction editor with reset. Revoke AI confirmation and stale searches after changes.

## 3. Favorites, tags and notes

Files: `wechat_memory/message_library.py`, worker workspace handlers, Native workspace models/viewmodel/dialog/tab; `test_message_workspace.py` and `WorkspaceTests.cs`.

- [x] Store `(namespace, physical_key)` with favorite, tags, note and bounded display snapshot in one SQLite transaction. No public-ID-only lookup. Bound 20 tags/40 chars each, note 4000 chars, response page 50 items.
- [x] Test persistence across instances, account A/B/A isolation, duplicate IDs, stale row refusal, clear/delete and text/tag filtering.
- [x] Add message “收藏 / 标签 / 备注…” dialog and paginated searchable library tab. Reopening a saved record validates the original row before navigating; unavailable rows keep their saved note readable.

## 4. Incremental archive

Files: `wechat_memory/incremental_archive.py`, `message_workspace.py`, `offline_import.py`, Native workspace picker/command.

- [x] Test repeat runs add zero rows; same-time/late rows survive; duplicate IDs remain distinct; foreign/modified archives, wrong source, write failure and concurrency preserve prior output.
- [x] Merge by stable source and physical row key into JSON v2. Keep an app-owned archive marker and source/conversation binding. Scan the complete explicitly selected range; no timestamp watermark. Preserve missing historical rows, update existing rows and atomically publish only after complete validation.
- [x] Add a save picker and show added/updated/unchanged/total counts. Imported v2 retains `archive_id` internally so reimport/reorder does not collapse duplicates. No implicit scheduling or publishing.

## 5. Continuous integration

Files: `.github/workflows/ci.yml`, `docs/research/workflow-completion.md`.

- [x] Run Python regression/tooling tests, Native Release tests and WinUI build on Windows for push/PR/manual triggers; least privilege, timeouts, pinned actions, upload failure evidence. No real WeChat, model download, packaging or release action.
- [x] Verify workflow structure and execute equivalent local checks. Remote CI is unverified until this branch is explicitly pushed.

## 6. Final acceptance

README, protocol and usage documentation now cover all six features. Final qualification runs after the source/document snapshot freezes:

1. Python full regression and Native Release regression/build; preserve initial and final results separately.
2. A fresh isolated local evaluation candidate, packaged worker smoke and actual WinUI fixture acceptance. No installed-app replacement.
3. Write the observed pass/fail state, source snapshot, test counts, UI layers and limitations to `artifacts/workflow-completion-validation-20261229-01/acceptance.json` and the candidate-side acceptance record. These records, rather than this implementation checklist, decide completion. No commit/push/merge/release is authorized by this plan.

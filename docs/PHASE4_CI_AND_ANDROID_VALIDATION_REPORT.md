# Phase 4 report: CI repair, release APK and Android validation

Date: 2026-12-16 · Branch: `main` · Starting commit:
`b9231d0283286cb566011c627f8d3119c3c2af92`

## 1. Original failures and root causes

### Backend CI (run 49761262095, failed at "Validate database migrations")

`backend/alembic/versions/0002_flashcards_videos.py` used a raw
`op.alter_column` for `lesson_transcript_entries.started_at`. SQLite has no
`ALTER COLUMN`; Alembic's `render_as_batch` only affects autogenerate, not
explicit operations, so CI failed with
`sqlite3.OperationalError: near "ALTER": syntax error`.

The migration targets both SQLite (CI/dev) and PostgreSQL (production).

### Flutter CI (run 49761262126, failed at "Test")

Two tests asserted UI that no longer exists; the application was not regressed:

- `app_shell_sheet_navigation_test`: expected an `Explore` label. The feature orb
  now opens the anchored menu with Flashcards / Discover Videos / Test Yourself.
- `home_menus_and_loader_test`: expected the home session menu to use the
  shared `showTranslucentMenuAnchored`. The current design is the anchored
  `_SessionPopupMenu` (Rename / Delete / Share) opened with `showGeneralDialog`.

### Additional local-suite failures

With the server `.env`, 14 tests failed. `REGISTRATION_DISABLED=true` caused the
three auth failures (CI has no `.env`). The rest were stale assertions
(adaptive-pedagogy prompt wording, internal `illustrate_on_board` exposure,
lesson-memory phrasing) and one stale resume expectation: after notes exist the
lesson is finished, so resume correctly returns 409.

## 2. Files modified

| file | change |
|---|---|
| `backend/alembic/versions/0002_flashcards_videos.py` | `batch_alter_table` for upgrade + downgrade |
| `backend/tests/test_adaptive_pedagogy.py` | current prompt wording |
| `backend/tests/test_board_intent_pipeline.py` | illustration is internal |
| `backend/tests/test_graph_lesson_memory.py` | current persona phrase |
| `backend/tests/test_notes.py` | ended lesson resume is a documented 409 |
| `backend/tests/test_realtime_async_drawing.py` | illustration not advertised |
| `app/test/app_shell_sheet_navigation_test.dart` | current feature menu |
| `app/test/home_menus_and_loader_test.dart` | current anchored session menu |
| `app/android/gradle.properties` | 1.5G heap, 1 worker (8G OOM-killed this 3.8G host) |
| `app/android/.gitignore` | ignore generated `.kotlin/` |

No production teaching code was changed in this phase.

## 3. Backend migration compatibility

| check | result |
|---|---|
| fresh SQLite `alembic upgrade head` | PASS |
| SQLite downgrade 0002→0001 then upgrade 0001→0002 | PASS |
| `started_at` nullable after upgrade | PASS |
| foreign keys and indexes preserved after SQLite table copy | PASS |
| PostgreSQL offline SQL for 0001→0002 | plain `ALTER TABLE lesson_transcript_entries ALTER COLUMN started_at DROP NOT NULL` |
| CI command `alembic upgrade head` + `alembic current \| grep (head)` | PASS |

## 4. Backend test results

- Full suite, CI-equivalent (`REGISTRATION_DISABLED=false`):
  **741 passed, 0 failed**.
- CI lint gate `ruff check --select E9 app tests`: **All checks passed**.
- `python -m compileall -q app`: PASS.

## 5. Flutter test results

- Full suite: **389 passed, 0 failed**.
- Both previously failing navigation tests pass individually.
- `flutter build web --release` (production defines): **PASS**.
- Release APK build: **PASS** (see §8).

## 6. Static analysis

- `flutter analyze lib --no-fatal-infos --no-fatal-warnings` (CI step):
  **no errors** (pre-existing warnings/infos only).
- `dart format` applied to the modified Dart test files.

## 7. GitHub Actions (commit `c11320c`)

| workflow | result | link |
|---|---|---|
| Backend CI | **success** | https://github.com/vantlab0/clasrum/actions/runs/49794421020 |
| Build APK (Flutter CI) | **success** | https://github.com/vantlab0/clasrum/actions/runs/49794420816 |
| Secret scanning | **success** | https://github.com/vantlab0/clasrum/actions/runs/49794420905 |

Both pipelines were failing at the starting commit and are green at
`c11320c`.

## 8. Release APK

| field | value |
|---|---|
| path | `/opt/clasrum/app/build/app/outputs/flutter-apk/app-release.apk` |
| size | 24 641 268 bytes (24.6 MB) |
| sha256 | `2057ad9b780d213452ae5829a61005fd90eef1b7eb7a0edb31fe33ab45b4ae00` |
| package | `com.pwony.app` |
| version | versionName `1.0.0`, versionCode `1` |
| SDK | min 24, target/compile 36 |
| variant | release, arm64 Dart AOT (plugin native libs for arm/arm64/x64) |
| signing | existing project config: **Android Debug certificate** (`CN=Android Debug`) — installable, not store-ready |
| API config | production `https://mingbai.vantlabltd.com` embedded (verified in `libapp.so`); Supabase defines from `app/web.env` |
| engine selection | server-side `TEACHING_ENGINE`; the client is engine-agnostic and handles both message sets |

The Gradle daemon was right-sized after the 8G template heap was OOM-killed on
this 3.8G host. No signing credentials or API secrets are committed.

## 9. Physical / emulator device

- **Android physical device: NOT AVAILABLE** (`adb devices` empty; only a
  Linux desktop Flutter target).
- **Emulator: NOT AVAILABLE** (no `/dev/kvm` on this host).
- The APK was therefore **not installed or launched**. This is explicitly a
  device-availability block, not a passing result.

Manual verification: follow `docs/DEVICE_TEST_MATRIX.md` (install
`adb install -r app-release.apk`, then the checklist).

## 10. Segment-engine results

No segment-engine code changed in this phase. The segment-teaching tests remain
green within the 741-passing backend suite and the Flutter 389-passing suite.
The latest live provider evidence remains `docs/PHASE3_VALIDATION_REPORT.md`
(Qwen teaching/DRAW, Grok TTS streaming, Whisper, interruption → answer →
resume). Live validation was not re-run because no engine code changed.

## 11. Remaining failures and limitations

- No physical Android or iOS verification (device unavailable).
- The release APK is debug-signed by the existing configuration; a production
  keystore is required for distribution.
- The build host is memory-constrained; Gradle is tuned to 1.5G.

## 12. Deployment recommendations

1. CI is green at `c11320c`; keep the migration batch change when deploying.
2. Use a real release keystore before distributing the APK.
3. Install the APK on a physical device and run `docs/DEVICE_TEST_MATRIX.md`.
4. Keep `TEACHING_ENGINE=qwen_realtime` until the device checklist passes, then
   switch to `segment`.
5. Rollback remains `TEACHING_ENGINE=qwen_realtime`.

## 13. Commits

- `34e5b89` fix(backend): make migration 0002 portable to SQLite
- `f9fa3d2` test(backend): align stale assertions with the current engine
- `c11320c` fix(flutter): current navigation test expectations and low-memory Gradle config
- the documentation commit containing this report follows on `main`

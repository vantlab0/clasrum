# CLASRUM — Master Repair & Completion: Delivery Report

Branch: `repair/phase0-7`. Nothing was rebuilt; existing architecture, components,
APIs, design tokens and the live-lecturer / LangGraph / realtime (Qwen) systems
were preserved. No placeholder/demo production data. No hardcoded secrets.

---

## Phase 0 — Audit + critical repairs

### What was already working
- FastAPI + SQLAlchemy async backend; existing `lessons`, transcript, board,
  notes, flashcards, quiz, video, auth (local JWT + optional Supabase) APIs.
- LangGraph teaching engine (`app/graph/`) with durable checkpointing
  (Postgres / SQLite sibling / in-memory), per-lesson memory isolation,
  deterministic planner, realtime Qwen hub + WebSocket, blackboard rendering.
- Flutter app with premium bottom-sheet infrastructure, app shell + 3-tab dock,
  profile menu, realtime client, blackboard, voice (live push-to-talk),
  `image_picker` + `camera`, `flutter_math_fork`, `flutter_svg`.
- Alembic baseline migrations `0001`–`0003`; backend test suite (390) + Flutter
  suite green on `main` except a pre-existing stale `app_shell` test (rewritten).

### Security repairs (no secrets printed; values intentionally NOT reproduced)
- Removed hardcoded SSH password + sudo feeding from `deploy_vps.py`,
  `deploy_vps_full.py`, `scripts/deploy.py`, `scripts/ssh_run.py`,
  `scripts/upload_one.py`, `test_ssh.py`. Credentials now read ONLY from
  environment (`CLASRUM_SSH_*`, etc.); key auth supported; sudo password fed via
  stdin; remote `.env` written `0600`; local `.env` / `.venv` never uploaded.
- Removed embedded Qwen/DashScope API key(s) + weak `JWT_SECRET` from
  `deploy_vps_full.py` / `scripts/deploy.py`; now env-only. Not logged.
- Removed hardcoded Supabase publishable key + URL from `.github/workflows/
  flutter.yml` (→ `secrets.*`), `scripts/build_web.sh`, `app/web.env`.
- `.env.example` / `production.env.template` de-weakened (`JWT_SECRET=`, no
  private addresses; `realtime.avelut.xyz`); `docker-compose.yml` requires
  `JWT_SECRET`, `POSTGRES_PASSWORD`; `POSTGRES_PASSWORD` env; no `change-me`.
- Backend refuses to start in production with a dev/weak `JWT_SECRET`
  (`app/main.py`).
- Production API default → `https://realtime.avelut.xyz` (`app/lib/core/
  config.dart`); dev still overrides `--dart-define=API_BASE_URL=...`.
- **Secret scanning**: `.github/workflows/secret-scanning.yml` (gitleaks,
  full history), `.gitleaks.toml`, `.pre-commit-config.yaml`, offline
  `scripts/secret_scan.py` (never prints values, non-zero exit).
- **Git history**: inspected full history; exposed secrets exist in historical
  commits. NOT rewritten here (destructive; needs owner coordination).
  `docs/SECURITY.md` documents **immediate rotation** + `git filter-repo`
  cleanup for the owner + GitHub secret-scanning/push-protection. See
  "Outstanding issues".

### Database migration repair
- Found drift: `Lesson.mode` in model but no migration. Added `0004_mingpt_
  topics` (additive, idempotent, SQLite + Postgres):
  `lessons.mode` (default `general_chat`), `lessons.course_id/course_title/
  topic_id/topic_title`, `lesson_plans.plan`, `lesson_transcript_entries.
  attachments`, `courses`, `course_topics`, `uploads`.
- Verified `alembic upgrade head` on scratch DB; diffed every ORM table/column
  vs migrated schema → **consistent**; `alembic_version=0004`. Existing dev DBs
  (which used `create_all`) get safe server defaults.

---

## Phase 1 — Complete Topics library

- Topics destination replaces Profile in bottom nav (Home / MiniGPT / Topics);
  `#1677FF` `AppColors.primary`; active states; existing typography/spacing/
  components. (App palette `AppColors.primary` set to `0xFF1677FF`.)
- Full-screen `showPremiumBottomSheet(fullHeight: true)`, safe areas, swipe
  dismiss, drag handle, `isDismissible`, `enableDrag`, single sheet (no nested
  drawers); in-drawer content transition courses → topics (no second modal).
- **Courses screen**: "Your Courses" + count; top search filtering real data;
  compact horizontal `_CourseCard` (icon/artwork, title, topic count, right
  arrow, compact height, white surface, restrained blue); real `GET /courses`
  (auth, ownership, ordering, pagination, `q`, 30s cache); loading/empty/error/
  retry; add-course; **placeholder data deleted**.
- **Topics screen**: back; course title; topic count; topic search; two-column
  `GridView.builder` `mainAxisExtent`, consistent heights, wrapping titles,
  number badge + blue accent + arrow; real `GET /courses/{id}/topics`;
  filtering; ordering; efficient; loading/empty/error/retry; add-topic.
- **Topic selection**: validate course+topic → `POST /conversations`
  `conversation_mode=topic_learning` → backend persists course id/title + topic
  id/title + initializes LangGraph + persists structured plan → navigate to
  dedicated MiniGPT. Never an old conversation; never Flutter-local-only.
- New backend `app/api/courses.py` (`GET/POST /courses`, `GET /courses/{id}`,
  `GET/POST /courses/{id}/topics`, ordering, `q`, pagination, ownership).

---

## Phase 2 — MiniGPT conversation architecture (LangGraph)

- Conversation = existing `lessons` row + `session_metadata`; backend owns
  identity + metadata. New `app/api/conversations.py` + `app/conversations/`.
- Two **independent** modes (server-authoritative from `lessons.mode`, restored
  on history load, `GET /conversations/{id}/state`):
  - `conversation_mode = topic_learning`
  - `conversation_mode = general_chat`
- **Never** trust client system prompt (`extra="forbid"`, never read); never
  infer mode from content; one mode can't overwrite the other; `_run_action`
  re-asserts `conversation_mode` from DB.
- Correct server-built system prompts (`app/graph/prompts.py`:
  `MINI_GPT_TOPIC_LEARNING_PROMPT`, `MINI_GPT_GENERAL_CHAT_PROMPT`,
  `mini_gpt_system_prompt`). Topic-learning adds course/topic + persisted plan
  + per-conversation memory + current concept + progress. General chat: no
  auto lesson plan, no forced stages, no lecturer unless asked.
- topic_learning requires validated owned course + matching topic (422/403/404).
- **Structured lesson plan persisted before teaching**; required fields:
  `objectives`(learning objectives), `prerequisites`, `teaching_stages`,
  `concepts`, `examples`, `understanding_checks`, `exercises`,
  `final_assessment`, `completion_criteria`; `lesson_plans.plan` + checkpoint.
- Existing LangGraph reused (no second engine); conversation-specific
  checkpoint `thread_id == conversation id`; `lesson_checkpoints` resume index;
  **conversation_mode** added to `LessonState` + `normalize_state` (the
  previously-identified bug) + preserved in checkpoints.
- **Progression + personalization**: hidden `<assessment>` protocol →
  `record_answer` / `update_progress` / `advance_concept`; understanding
  tracking; **misconception + mistake memory** (`StudentConceptMastery.
  misconceptions`, per-lesson `kind=difficulty`); per-student + per-course/
  topic isolation; **no duplicate lesson init**; safe retry (idempotent).
- Patient human private lecturer; one small concept at a time; not answer-dump.
- **Ownership**: `require_lesson_owner`; course/topic ownership; student id
  never client-supplied.
- LLM via existing OpenAI-compatible Qwen endpoint; honest marked fallback when
  no key (not a mock); **streaming SSE** `POST .../messages/stream`.
- **Persistence**: user + assistant turns in `lesson_transcript_entries`
  (+`attachments`); mode + context persisted; resume after reconnect/restart.
- **Tests both modes** + persistence + ownership + no-client-prompt.

---

## Phase 3 — Dedicated full-screen MiniGPT page

- `MinGptChatScreen` is a full `Scaffold` page; **not** a Notes-style bottom
  sheet; `app_shell` pushes `MaterialPageRoute`; Topics sheet preserved; topic
  → dedicated page; Topics drawer not stacked.
- **Header**: left = general → circular translucent two-line button (first
  longer, second shorter, left-aligned) opening sidebar; topic_learning →
  circular translucent **back arrow** (no sidebar); returns to Topics context.
  Right = compact translucent **pill** with **new-chat** + **three-dot**.
- **New-chat icon**: custom `CustomPaint` incomplete square + diagonal pen to
  bottom-left. New chat creates a separate `general_chat`.
- **Three-dot anchored popup**: Profile, Settings, Logout, Upgrade to Pro; uses
  existing routes + `AuthService.signOut`. (`PopupMenuButton`.)
- Keyboard-aware; `SafeArea`.

---

## Phase 4 — MiniGPT input bar (exact replication; native Flutter, no WebView)

`MiniGptInputBar`:
- responsive max ~440 / ~540 focused; **50px** empty; `rgba(45,45,45,0.95)`;
  `#3E3E3E` border; `#525252` focus; 999 radius; 12px backdrop blur; shadow
  0 8 30 `rgba(0,0,0,.75)`; left 8 / right 6; Inter 16; placeholder "Reply to
  MiniGPT" `#8E8E93`; white; transparent; single-line → multiline expand;
  keyboard insets; `resizeToAvoidBottomInset`.
- **plus 36** icon 21 `#E5E5E5`, transparent + pressed `#3A3A3A`; **anchored
  popup**: Gallery (image picker), Camera (device camera), Upload file
  (`file_picker`, documents + files); real `POST /uploads`; shown pre-send;
  removable; progress; errors.
- **mic 32** icon 19 `#E5E5E5`; **real `speech_to_text`** dictation (not a
  dead button; honest unavailable message).
- **right action 36 `#3366FF`** pressed `#2955DB`, white; **empty → custom
  five-bar waveform** (voice mode / dictation); **text → upward send arrow**;
  immediate; submit; **no duplicate submissions**; loading/streaming; restore.
- "Use existing voice-input functionality" → `speech_to_text` + live voice;
  MiniGPT voice-mode hook.

---

## Phase 5 — AI response renderer

`AiResponseRenderer` (+`AiHtmlRenderer`, `AiContentSanitizer`):
- **AI responses NOT in rectangular bubbles**; document-like on surface; only
  user messages are bubbles.
- **Markdown** (`flutter_markdown_plus`); headings; paragraphs; lists; tables;
  code + light syntax highlighting; **inline + block LaTeX** `$`/`$$`/`\(`/
  `\)`/`\[`/`\]`, **KaTeX-compatible** `flutter_math_fork`; **sanitized SVG**
  (`flutter_svg`); **images** (`_SafeImage`, safe schemes); block + inline HTML.
- **Sanitization**: drop `script/style/iframe/object/embed/form/...`, `on*`,
  `style`, `javascript:`/`file:`/`data:text/html`/`vbscript:`, SVG
  `script/foreignObject/a`, external refs; no WebView; no local file; no
  arbitrary navigation; safe http(s) links only.
- **Images**: real retrieval `GET /images/search` (**Wikimedia Commons** no
  key; optional **Unsplash**/**Pexels** keys); attribution + license; **never
  invent URLs**; safe sources. (`app/images/`.)
- **Streaming-safe**: incomplete Markdown/HTML/LaTeX never crashes; progressive;
  **only streaming message rebuilds** (keyed `ListView.builder`, not whole
  conversation/token); perf for long conversations.

---

## Phase 6 — Sidebar + conversation history

`MiniGptSidebar` drawer: New chat; quick actions; **real backend** recent
conversations; **date grouping** (Today/Yesterday/7d/30d/Earlier); Profile;
Settings; restores conversation id + **mode** + messages + LangGraph state +
topic context; new separate general chat; no fake history.

---

## API changes (additive; no breaking removals)

- `POST /api/v1/conversations`, `GET /conversations`, `GET /conversations/{id}`,
  `GET /conversations/{id}/messages`, `GET /conversations/{id}/state`,
  `GET /conversations/{id}/transcript`, `POST /conversations/{id}/messages`,
  `POST /conversations/{id}/messages/stream`. `conversation_mode`; strict;
  no client system prompt; ownership.
- `GET/POST /api/v1/courses`, `GET /courses/{id}`, `GET/POST /courses/{id}/
  topics`.
- `POST /api/v1/uploads`, `GET /uploads/{id}` (auth, ownership, type/size
  checks, safe serving).
- `GET /api/v1/images/search`.
- `Lesson.mode`, `course_*`, `topic_*`; `LessonPlan.plan`; transcript
  `attachments`; `LessonState.conversation_mode`.
- MiniGPT `ConversationService`, `CourseService`, `UploadService` (Flutter).

---

## Database migrations created
- `backend/alembic/versions/0004_mingpt_topics.py`. (No model change left
  without a migration; verified model↔schema.)

---

## Dependencies introduced
Flutter: `speech_to_text`, `flutter_markdown_plus`, `markdown`, `html`, `xml`,
`file_picker`, `url_launcher`. (No WebView; `flutter_math_fork`, `flutter_svg`,
`image_picker`, `camera`, `http` already present.) Removed attempted
`flutter_html` (incompatible); used a safe native HTML renderer instead.
Backend: `python-multipart`.

**Platform manual config** (cannot verify here): iOS `NSCameraUsageDescription`
+ `NSMicrophoneUsageDescription`, `NSSpeechRecognitionUsageDescription`;
Android `RECORD_AUDIO`, `CAMERA`, speech permissions; web speech APIs;
Unsplash/Pexels keys optional. Secret-scan + gitleaks action run in CI.

---

## Phase 7 — Tests actually executed + results

- **Backend**: `cd backend && .venv/bin/python -m pytest` → **390 passed**
  (incl. `test_conversations`, `test_courses`, `test_mini_gpt_modes`,
  `test_conversation_mode_state`, full live/blackboard/WebSocket regression).
- **Alembic**: `alembic upgrade head` scratch + model↔schema diff → consistent.
- **Flutter**: `flutter analyze` → **0 errors**; `flutter test` → **214 passed**
  (incl. `mini_gpt_input_bar`, `ai_response_renderer`, `topics_bottom_drawer`,
  rewritten `app_shell_sheet_navigation`, existing blackboard/live suite).
- **Secret scan**: `scripts/secret_scan.py` → clean; no secret printed.
- Existing live tutor / blackboard / WebSocket / auth: regression tests green.

NOT claimed: no test was marked passed without executing; platform camera/
mic on-device and real Qwen streaming need a device + keys (see below).

---

## Outstanding issues requiring manual configuration / owner action

1. **Rotate exposed secrets NOW** (SSH pwd, Qwen key(s), any Supabase service
   role, JWT secret); see `docs/SECURITY.md`. Clean Git history with
   `git filter-repo` **after** rotation, **with repository-owner coordination**
   (not rewritten here; destructive shared-history op). Enable GitHub secret
   scanning + push protection.
2. **No language-model key in this env**: MiniGPT uses real model when
   `QWEN_API_KEY`/`NOTES_API_KEY` set; otherwise honest marked fallback +
   deterministic LangGraph plan. Set keys for production AI.
3. **Realtime Qwen** `QWEN_API_KEY`, `QWEN_REALTIME_URL` for live tutor.
4. **Camera/Mic/Speech** platform permissions + entitlements (above).
5. **Image APIs**: optional `UNSPLASH_ACCESS_KEY`, `PEXELS_API_KEY`.
   Wikimedia Commons needs no key; attribution surfaced.
6. **Production JWT_SECRET** strong (≥32) required; production refuses dev
   default. `DATABASE_URL`, `CORS_ORIGINS`, etc. from env.
7. **Supabase** `SUPABASE_URL`, `SUPABASE_ANON_KEY`/publishable via env/CI
   secrets; not committed.
8. **Course population**: real empty library + `POST /courses` +
   `POST /courses/{id}/topics` (no demo data); no automatic seeding.
9. Pre-existing `flutter analyze` infos (deprecations etc.) remain; 0 errors.

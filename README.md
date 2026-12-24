<div align="center">

# MingBai

### Don't just get answers. Understand.

**Your personal AI classroom for real understanding.**

Talk to an AI tutor, watch ideas come alive on an interactive blackboard, ask questions naturally, and practise until it clicks.

[Get Started](#getting-started) · [How It Works](#how-mingbai-teaches) · [For Developers](#for-developers)

<br/>

<!-- Replace this placeholder with a real product hero image (recommended: 1600x900). -->
<!-- ![MingBai product hero](docs/assets/mingbai-hero.png) -->
**[Product hero image placeholder — add `docs/assets/mingbai-hero.png`]**

</div>

---

## A classroom that listens, explains, and shows the work

MingBai is an AI-powered learning app built for students who want more than a chat reply. It combines a live voice tutor with an interactive, continuously expanding blackboard so explanations feel like a real lesson—not a wall of text.

When a concept is hard, MingBai can slow down, draw it out, show the steps, and let you interrupt with the exact question that is blocking you.

> **MingBai is your personal AI classroom.** Talk to your AI tutor, watch difficult concepts come to life on an interactive blackboard, ask questions naturally, and practise until you understand.

## See the experience

<!-- Replace these placeholders with real screenshots/GIFs from the app. -->
| Live tutoring session | Interactive blackboard | Practice & revision |
|---|---|---|
| **[Screenshot placeholder]**<br/>`docs/assets/screenshot-live-tutor.png` | **[Screenshot placeholder]**<br/>`docs/assets/screenshot-blackboard.png` | **[Screenshot placeholder]**<br/>`docs/assets/screenshot-practice.png` |
| Ask out loud and get a guided explanation in real time. | Follow diagrams, steps, and notation as the lesson unfolds. | Review with flashcards, quizzes, and saved lesson notes. |

## Why students choose MingBai

| What you need | How MingBai helps |
|---|---|
| **Understand, not memorise** | The tutor explains concepts step by step and adapts when you ask follow-up questions. |
| **See the idea** | The blackboard visualises maths, diagrams, and worked examples while the tutor talks. |
| **Learn actively** | Interrupt anytime, test yourself, and revisit what you learned. |
| **Study on your device** | Built with Flutter for a responsive experience on mobile and tablet. |

## The interactive blackboard

The blackboard is at the heart of MingBai. It is not a static slide deck—it is a live teaching surface that grows with the lesson.

- **Continuously expanding canvas** that gives the lesson room to breathe.
- **Real-time board updates** synchronized with the tutor's explanation.
- **Mathematical notation and SVG illustrations** for STEM-heavy topics.
- **Clear visual layout** designed to keep steps, labels, and diagrams readable.
- **Saved lesson visuals** so you can revisit what was taught.
- **Built for touch** on phones and tablets.

## The live AI tutor

MingBai's tutor is designed for natural, back-and-forth learning.

- **Voice-first tutoring** powered by real-time speech interaction.
- **Natural interruptions**—ask a question the moment you’re confused.
- **Guided explanations** that break problems into manageable steps.
- **Session recovery handling** for real-world connection issues.
- **Teaching that stays in sync** with what appears on the board.

## How MingBai teaches

1. **Learn** — Start a lesson and tell MingBai what you want to understand.
2. **Understand** — Listen to the tutor and follow the explanation on the blackboard.
3. **Practise** — Work through examples and ask questions when something doesn’t feel clear.
4. **Test** — Check your understanding with quizzes and assessments.
5. **Revise** — Come back to saved lessons, notes, and flashcards.

## Built for the way students actually study

- **Flashcards** for quick recall and spaced revision.
- **Quizzes & practice** to confirm you really understand.
- **Saved lessons and notes** so your progress doesn’t disappear.
- **Progress-aware learning** that helps you pick up where you left off.
- **STEM-friendly explanations** with visual steps and notation.

## Who MingBai is for

MingBai is especially useful for:

- University and college students tackling demanding courses.
- STEM learners working through maths, physics, engineering, and related subjects.
- Students studying in the US, UK, and Europe who want a clearer, more personal way to learn.
- Anyone who learns better by asking questions and seeing the explanation.

## Why MingBai feels different

Most AI study tools stop at an answer. MingBai is built around the full learning moment: the question you ask out loud, the visual explanation that makes it click, the follow-up you need right after, and the practice that helps it stick.

It’s not just a chatbot. It’s a guided learning experience.

## Technology & architecture

MingBai is a production-minded Flutter + FastAPI application.

- **Frontend:** Flutter (mobile, tablet, web) with a native interactive blackboard.
- **Backend:** FastAPI (Python) with REST and real-time lesson sessions.
- **Realtime tutoring:** server-managed live voice session bridge (the provider key stays on the backend).
- **Visual teaching:** structured board events, snapshots, and synchronized lesson rendering.
- **Learning features:** notes, flashcards, quizzes, lesson history, and billing/entitlement services.
- **Data/Auth:** PostgreSQL/SQLite-compatible SQLAlchemy models, JWT auth, optional Supabase auth compatibility.

> Technical details below are for developers and contributors.

## For developers

<details>
<summary><strong>Repository layout</strong></summary>

```text
app/                 Flutter client (mobile/tablet/web)
backend/             FastAPI backend (REST + realtime)
docs/                Architecture, contracts, environment, billing, security
scripts/             Build/deploy helpers
docker-compose.yml   Local/prod-style service wiring
```

</details>

<details>
<summary><strong>Backend local setup</strong></summary>

```bash
cd backend
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # or use the repo-level env template as needed
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

The API is served under `/api/v1` by default (see `backend/app/config.py`).

</details>

<details>
<summary><strong>Flutter app setup</strong></summary>

```bash
cd app
flutter pub get
flutter run
```

Useful builds:

```bash
flutter test
flutter build apk --release
flutter build web --release
```

If you deploy the web build under a sub-path, pass the matching `--base-href` (for example `/clasrum/` in the current deployment script).

</details>

<details>
<summary><strong>Configuration notes</strong></summary>

- Backend runtime settings live in `backend/app/config.py` and environment files.
- Realtime voice requires Grok Live configuration on the backend.
- Billing supports catalog-driven plans; payment providers are enabled only when their credentials/config are present.
- Do not commit secrets. Use environment variables / secret managers for production.

</details>

## Contributing

Contributions are welcome. Please keep changes focused, preserve the existing teaching/blackboard architecture, and run relevant tests before opening a PR.

Suggested checks:

```bash
cd backend && pytest
cd app && flutter test
```

## License

No license file is currently included in this repository. Add a `LICENSE` file before distributing or accepting external contributions under specific terms.

---

<div align="center">

**MingBai** — learn with a tutor that can actually show the work.

</div>

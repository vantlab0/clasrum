"""Deployment configuration contracts (compose, Dockerfile, CI).

These assert the *content* of the deployment wiring: PostgreSQL must not
be publicly bound, migrations must gate backend startup, persistent
storage must survive, and CI must run the suites. They do not merely
check that files exist.
"""
from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _read(rel: str) -> str:
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def test_postgres_is_not_publicly_exposed() -> None:
    compose = _read("docker-compose.yml")
    # The public all-interfaces bind is gone...
    assert '"5432:5432"' not in compose
    assert "'5432:5432'" not in compose
    # ...and host administration, if enabled, is localhost-only.
    assert "127.0.0.1:5432:5432" in compose


def test_migrations_gate_backend_startup() -> None:
    compose = _read("docker-compose.yml")
    assert "migrate:" in compose
    assert "service_completed_successfully" in compose
    assert "alembic upgrade head" in _read("backend/scripts/docker_entrypoint.sh")
    dockerfile = _read("backend/Dockerfile")
    assert "docker_entrypoint.sh" in dockerfile
    # The one-shot migrate service must use the same image build.
    assert compose.count("context: ./backend") == 2


def test_database_storage_is_persistent() -> None:
    compose = _read("docker-compose.yml")
    assert "classroom_pg:/var/lib/postgresql/data" in compose
    assert "\nvolumes:\n  classroom_pg:" in compose


def test_ci_runs_all_suites() -> None:
    flutter_ci = _read(".github/workflows/flutter.yml")
    assert "flutter test" in flutter_ci
    assert "flutter analyze" in flutter_ci
    assert "flutter build web --release" in flutter_ci
    # APK releases live only in the signed Android Release workflow.
    assert "flutter build apk" not in flutter_ci

    android_release = _read(".github/workflows/android-release.yml")
    assert "flutter build apk --release" in android_release
    assert "actions/upload-artifact" in android_release
    assert "ANDROID_KEYSTORE_BASE64" in android_release
    assert "runs-on: ubuntu-latest" in android_release

    android_repair = _read(".github/workflows/android-repair.yml")
    assert "workflow_run" in android_repair
    assert "opencode run --standalone" in android_repair
    assert "actions: read" in android_repair
    assert "issues: write" in android_repair

    backend_ci = _read(".github/workflows/backend.yml")
    assert "pytest -q" in backend_ci
    assert "ruff check --select E9" in backend_ci
    assert "alembic upgrade head" in backend_ci

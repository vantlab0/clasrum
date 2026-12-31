import pytest

from app.lesson_config.service import _fallback, _normalize, generate_lesson_config


def test_normalize_math():
    r = _normalize({'subject':'Mathematics','subject_category':'mathematics','domain':'Algebra','category':'Algebra','subcategory':'Quadratic equations','topic':'quadratic equations','learning_focus':'solve quadratics','teaching_methodology':'step_by_step','teaching_approach':'step by step','lesson_objective':'learn_topic','objective_mode':None,'academic_level':'high school','reasoning':'ok'}, topic='quadratic equations')
    assert r['subject_category'] == 'mathematics'
    assert r['teaching_methodology'] == 'step_by_step'
    assert r['lesson_objective'] == 'learn_topic'
    assert r['subcategory'] == 'Quadratic equations'


def test_normalize_physics_question_solving():
    r = _normalize({'subject':'Physics','domain':'Mechanics','category':'Kinematics','subcategory':'Projectile motion','teaching_methodology':'numerical','lesson_objective':'solve_question','objective_mode':'worked','teaching_approach':'work through numbers'}, topic='projectile motion problem')
    assert r['subject_category'] == 'physics_engineering'
    assert r['lesson_objective'] == 'solve_question'
    assert r['objective_mode'] == 'worked'


def test_normalize_cs():
    r = _normalize({'subject':'Computer Science','domain':'Programming','category':'Algorithms','subcategory':'Sorting','teaching_methodology':'walkthrough','lesson_objective':'learn_topic','objective_mode':None,'teaching_approach':'code walkthrough'}, topic='how does quicksort work')
    assert r['subject_category'] == 'computer_science'
    assert r['teaching_methodology'] == 'walkthrough'


def test_normalize_history_exam_prep():
    r = _normalize({'subject':'History','domain':'World War II','category':'20th century','subcategory':'Causes of WWII','teaching_methodology':'cause_effect','lesson_objective':'exam_prep','objective_mode':None,'teaching_approach':'cause and effect'}, topic='What caused World War II?')
    assert r['subject_category'] == 'history'
    assert r['lesson_objective'] == 'exam_prep'
    assert r['objective_mode'] is None


def test_normalize_general_knowledge_preserves_labels():
    r = _normalize({'subject':'General Knowledge','domain':'Science','category':'Atmosphere','subcategory':'Sky color','teaching_methodology':'conceptual','lesson_objective':'learn_topic','objective_mode':None,'teaching_approach':'explain simply'}, topic='Why is the sky blue?')
    assert r['subject'] == 'General Knowledge'
    assert r['domain'] == 'Science'
    assert r['category'] == 'Atmosphere'
    assert r['lesson_objective'] == 'learn_topic'
    # must map to a valid registry subject category
    assert r['subject_category']


def test_normalize_invalid_empty_input_falls_back_safely():
    r = _normalize({}, topic='something random')
    assert r['subject_category'] == 'mathematics'
    assert r['lesson_objective'] == 'learn_topic'
    assert r['topic']


def test_fallback_shape():
    f = _fallback('test topic')
    assert f['source'] == 'fallback'
    assert f['topic'] == 'test topic'
    assert f['subject_category']
    assert f['teaching_methodology']


@pytest.mark.asyncio
async def test_generate_lesson_config_returns_fallback_when_no_key(monkeypatch):
    class S:
        effective_notes_api_key = ''
        effective_qwen_flash_api_key = ''
        notes_model = 'qwen3.7-flash'
        qwen_flash_model = 'qwen3.7-flash'
        notes_base_url = 'https://example.com/v1'
        qwen_flash_base_url = 'https://example.com/v1'
        notes_timeout_seconds = 60

    r = await generate_lesson_config(topic='Why is the sky blue?', description=None, learning_level=None, settings=S())
    assert r['source'] == 'fallback'
    assert r['topic'] == 'Why is the sky blue?'


@pytest.mark.asyncio
async def test_generate_lesson_config_handles_provider_failure(monkeypatch):
    from app.lesson_config import service as svc

    class FakeProvider:
        def __init__(self, *a, **k):
            pass
        async def complete(self, request):
            raise RuntimeError('boom')

    monkeypatch.setattr(svc, 'QwenFlashProvider', FakeProvider)

    class S:
        effective_notes_api_key = 'k'
        effective_qwen_flash_api_key = 'k'
        notes_model = 'qwen3.7-flash'
        qwen_flash_model = 'qwen3.7-flash'
        notes_base_url = 'https://example.com/v1'
        qwen_flash_base_url = 'https://example.com/v1'
        notes_timeout_seconds = 60

    r = await generate_lesson_config(topic='Explain calculus limits', description=None, learning_level=None, settings=S())
    assert r['source'] == 'fallback'
    assert r['subject_category']


@pytest.mark.asyncio
async def test_generate_lesson_config_normalizes_model_output(monkeypatch):
    from app.lesson_config import service as svc

    class FakeResp:
        content = {
            'subject_category': 'physics_engineering',
            'subject': 'Physics',
            'domain': 'Mechanics',
            'category': 'Motion',
            'subcategory': 'Projectiles',
            'topic': 'Projectile motion',
            'learning_focus': 'Understand trajectory',
            'teaching_methodology': 'numerical',
            'teaching_approach': 'Solve step by step with units',
            'lesson_objective': 'solve_question',
            'objective_mode': 'worked',
            'academic_level': 'high school',
            'reasoning': 'Physics problem solving.'
        }
        raw_text = ''

    class FakeProvider:
        def __init__(self, *a, **k):
            pass
        async def complete(self, request):
            return FakeResp()

    monkeypatch.setattr(svc, 'QwenFlashProvider', FakeProvider)

    class S:
        effective_notes_api_key = 'k'
        effective_qwen_flash_api_key = 'k'
        notes_model = 'qwen3.7-flash'
        qwen_flash_model = 'qwen3.7-flash'
        notes_base_url = 'https://example.com/v1'
        qwen_flash_base_url = 'https://example.com/v1'
        notes_timeout_seconds = 60

    r = await generate_lesson_config(topic='A ball is thrown...', description=None, learning_level=None, settings=S())
    assert r['source'] == 'ai'
    assert r['subject_category'] == 'physics_engineering'
    assert r['teaching_methodology'] == 'numerical'
    assert r['lesson_objective'] == 'solve_question'
    assert r['objective_mode'] == 'worked'

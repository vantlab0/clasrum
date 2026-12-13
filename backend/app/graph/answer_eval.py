"""Backend answer evaluation helpers (pure, no I/O).

The realtime model judges spoken answers and reports a verdict; for
calculations we additionally verify arithmetic independently here with a
safe AST evaluator (never ``eval``) so a correct numeric answer cannot be
marked wrong (or a wrong one right) purely on the model's say-so.

Verdicts: correct / partially_correct / incomplete / incorrect / unclear.
``incomplete`` = student is still solving (not a final answer — must not
be penalized or treated as completion). ``unclear`` = response could not
be understood (clarify, don't penalize).
"""
from __future__ import annotations

import ast
import math
import re

VERDICT_CORRECT = "correct"
VERDICT_PARTIAL = "partially_correct"
VERDICT_INCORRECT = "incorrect"
VERDICT_INCOMPLETE = "incomplete"
VERDICT_UNCLEAR = "unclear"
VERDICTS = frozenset(
    {VERDICT_CORRECT, VERDICT_PARTIAL, VERDICT_INCORRECT, VERDICT_INCOMPLETE, VERDICT_UNCLEAR}
)
# Non-final verdicts: the student has not submitted a finished answer.
NON_FINAL_VERDICTS = frozenset({VERDICT_INCOMPLETE, VERDICT_UNCLEAR})

_MAX_EXPR_CHARS = 200
_CONSTANTS = {"pi": math.pi, "e": math.e, "tau": math.tau}
_FUNCTIONS = {"sqrt": math.sqrt, "abs": abs}


def safe_numeric_eval(expr: object) -> float | None:
    """Evaluate a simple arithmetic expression, or None if not pure numeric.

    Whitelisted AST: numeric literals, + - * / ** % //, unary +/-, pi/e/tau,
    sqrt/abs calls. Anything else (names, attributes, other calls, huge
    exponents) returns None — callers treat that as "cannot verify".
    """
    text = str(expr or "").strip()
    if not text or len(text) > _MAX_EXPR_CHARS:
        return None
    # Strip math delimiters and thousands separators.
    text = text.strip()
    for open_d, close_d in ((r"\(", r"\)"), ("$$", "$$"), (r"\[", r"\]"), ("$", "$")):
        if text.startswith(open_d) and text.endswith(close_d) and len(text) > len(open_d) + len(close_d):
            text = text[len(open_d):-len(close_d)].strip()
            break
    text = text.replace(",", "").replace("\\,", "").replace("\\cdot", "*").replace("×", "*").replace("÷", "/")
    text = text.replace("^", "**")
    # LaTeX constructs -> Python-callable forms (bounded iterations).
    for _ in range(8):
        converted = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", r"((\1)/(\2))", text)
        converted = re.sub(r"\\sqrt\{([^{}]+)\}", r"sqrt(\1)", converted)
        if converted == text:
            break
        text = converted
    text = text.replace("\\left", "").replace("\\right", "").replace("\\!", "")
    if "%" in text:
        # Percentages only verify when the whole answer is a bare percent.
        if not re.fullmatch(r"[+-]?[0-9]*\.?[0-9]+\s*%", text):
            return None
        text = text[:-1].strip()
        try:
            value = float(text) / 100.0
        except ValueError:
            return None
        return value if math.isfinite(value) else None
    if not re.fullmatch(r"[0-9eE+\-*/().\s_a-zA-Z\\]+", text):
        return None
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError:
        return None

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise ValueError("non-numeric constant")
            value = float(node.value)
            if not math.isfinite(value):
                raise ValueError("non-finite")
            return value
        if isinstance(node, ast.Name):
            if node.id in _CONSTANTS:
                return _CONSTANTS[node.id]
            raise ValueError(f"unknown name {node.id}")
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = _eval(node.operand)
            return value if isinstance(node.op, ast.UAdd) else -value
        if isinstance(node, ast.BinOp):
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                return left / right
            if isinstance(node.op, ast.FloorDiv):
                return left // right
            if isinstance(node.op, ast.Mod):
                return left % right
            if isinstance(node.op, ast.Pow):
                if abs(right) > 12 or abs(left) > 1e6:
                    raise ValueError("exponent too large")
                return left ** right
            raise ValueError("op not allowed")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCTIONS:
            if len(node.args) != 1 or node.keywords:
                raise ValueError("bad call")
            return float(_FUNCTIONS[node.func.id](_eval(node.args[0])))
        raise ValueError("node not allowed")

    try:
        value = _eval(tree)
    except Exception:
        return None
    return value if isinstance(value, float) and math.isfinite(value) else None


def numeric_equivalence(expected: object, student: object) -> bool | None:
    """Backend arithmetic check: True/False when both sides are pure numeric
    expressions, None when either side cannot be verified numerically."""
    expected_value = safe_numeric_eval(expected)
    student_value = safe_numeric_eval(student)
    if expected_value is None or student_value is None:
        return None
    return math.isclose(student_value, expected_value, rel_tol=1e-3, abs_tol=1e-6)


def normalize_verdict(verdict: object, correct: bool | None) -> str:
    """Coerce model-supplied verdict/correct into the verdict vocabulary."""
    raw = str(verdict or "").strip().lower().replace(" ", "_").replace("-", "_")
    aliases = {
        "partial": VERDICT_PARTIAL,
        "partially": VERDICT_PARTIAL,
        "wrong": VERDICT_INCORRECT,
        "incompleteness": VERDICT_INCOMPLETE,
    }
    raw = aliases.get(raw, raw)
    if raw in VERDICTS:
        return raw
    return VERDICT_CORRECT if correct else VERDICT_INCORRECT


def resolve_verdict(
    *,
    expected_answer: object,
    student_answer: object,
    verdict: object = None,
    correct: bool | None = None,
) -> tuple[str, bool, bool]:
    """Resolve (verdict, correct_bool, backend_checked).

    Backend numeric equivalence wins when both sides verify numerically:
    equal -> correct; not equal -> incorrect (partial credit preserved
    only when the model itself judged it partially correct).
    """
    model_verdict = normalize_verdict(verdict, correct)
    equivalent = numeric_equivalence(expected_answer, student_answer)
    if equivalent is True:
        return VERDICT_CORRECT, True, True
    if equivalent is False:
        if model_verdict == VERDICT_PARTIAL:
            return VERDICT_PARTIAL, False, True
        if model_verdict in NON_FINAL_VERDICTS:
            return model_verdict, False, True
        return VERDICT_INCORRECT, False, True
    return model_verdict, model_verdict == VERDICT_CORRECT, False


def weighted_understanding(results: list[dict]) -> float:
    """Understanding as credit-weighted accuracy over FINAL results.

    correct=1.0, partially_correct=0.5, incorrect=0.0. Legacy results
    without a verdict fall back to their boolean ``correct`` flag.
    """
    if not results:
        return 0.0
    total = 0.0
    for item in results:
        verdict = str(item.get("verdict") or "")
        if verdict == VERDICT_CORRECT or (not verdict and item.get("correct")):
            total += 1.0
        elif verdict == VERDICT_PARTIAL:
            total += 0.5
    return round(max(0.0, min(1.0, total / len(results))), 4)


__all__ = [
    "NON_FINAL_VERDICTS",
    "VERDICT_CORRECT",
    "VERDICT_INCOMPLETE",
    "VERDICT_INCORRECT",
    "VERDICT_PARTIAL",
    "VERDICT_UNCLEAR",
    "VERDICTS",
    "normalize_verdict",
    "numeric_equivalence",
    "resolve_verdict",
    "safe_numeric_eval",
    "weighted_understanding",
]

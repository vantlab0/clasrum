"""Central, versioned Teaching Methodology registry.

One source of truth for how MingBai teaches each subject: subject category ->
teaching methodology -> structured profile. Profiles are resolved once at
lesson start and snapshotted with the lesson, so editing a profile never
changes a running or saved lesson.

The registry is data-driven: subject templates carry the shared pedagogy and
board/voice policies, methodology descriptors add their instructional pattern
and any overrides. No service duplicates a system prompt.
"""
from __future__ import annotations

import contextvars
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

REGISTRY_VERSION = 1
DEFAULT_SUBJECT = "mathematics"
DEFAULT_METHODOLOGY = "step_by_step"
LEGACY_PROFILE_ID = "legacy.general"
LEGACY_PROFILE_VERSION = 0


@dataclass(frozen=True)
class TeachingProfile:
    id: str
    version: int
    subject_category: str
    methodology: str
    name: str
    description: str
    teaching_pattern: tuple[str, ...]
    board_strategy: str
    diagram_policy: str
    calculation_policy: str
    interaction_policy: str
    qwen_rules: str
    grok_delivery: str
    assessment_policy: str
    #: Structured, enforceable board rules (data-driven; never trust the model).
    board_policy: dict[str, Any] = field(default_factory=dict)
    restrictions: tuple[str, ...] = ()

    def snapshot(self) -> dict[str, Any]:
        data = asdict(self)
        data["teaching_pattern"] = list(self.teaching_pattern)
        data["restrictions"] = list(self.restrictions)
        return data


@dataclass(frozen=True)
class Methodology:
    code: str
    name: str
    description: str
    pattern: tuple[str, ...]
    focus: str
    overrides: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SubjectTemplate:
    code: str
    name: str
    board_strategy: str
    diagram_policy: str
    calculation_policy: str
    interaction_policy: str
    qwen_rules: str
    grok_delivery: str
    assessment_policy: str
    restrictions: tuple[str, ...]
    methodologies: tuple[Methodology, ...]


def _m(code: str, name: str, description: str, pattern: Iterable[str], focus: str, **overrides: Any) -> Methodology:
    return Methodology(code, name, description, tuple(pattern), focus, overrides)


_MATH = SubjectTemplate(
    "mathematics", "Mathematics",
    board_strategy="One working line per board call; keep notation aligned and never dump prose on the board.",
    diagram_policy="Only draw when the methodology calls for it (graphs, geometry, applied models).",
    calculation_policy="Show the rule or formula before substituting; keep arithmetic exact and check the final answer.",
    interaction_policy="Ask the student to predict the next step before revealing it when the pace allows.",
    qwen_rules="Validate every step is mathematically justified; never skip a line that changes the result.",
    grok_delivery="Slow, precise delivery: say the operation in words, then the result. Never read raw LaTeX.",
    assessment_policy="Check understanding with one short problem after each cluster of steps.",
    restrictions=("Never invent a theorem or rule.", "Keep the student's given notation."),
    methodologies=(
        _m("step_by_step", "Step-by-step calculations",
           "Solve problems through clear working, one justified operation at a time.",
           ("state the problem", "choose the rule", "apply it", "simplify", "check the answer"),
           "working and correctness",
           board_strategy="One calculation per line, with the rule named on the line above it.",
           calculation_policy="Prioritize exact working and the final answer; no unrelated theory."),
        _m("conceptual", "Conceptual mathematics",
           "Understand why a mathematical idea works before doing heavy calculations.",
           ("intuition", "simple example", "definition", "why it works", "connect ideas"),
           "intuition and meaning",
           diagram_policy="Use sketches freely to build intuition."),
        _m("real_world", "Real-world / applied mathematics",
           "Model a realistic situation, compute, then interpret the result.",
           ("situation", "identify the problem", "extract variables", "choose a model", "calculate", "interpret"),
           "modelling and interpretation"),
        _m("proof", "Proof and derivation",
           "Establish a result with explicit assumptions and a rigorous logical chain.",
           ("assumptions", "statement to prove", "construction", "logical steps", "conclusion"),
           "rigor and justification",
           restrictions=("Never hand-wave a step.", "State every assumption.")),
        _m("graphical", "Graphical mathematics",
           "Explain mathematics visually through graphs, coordinate systems and diagrams.",
           ("visual setup", "plot", "features", "link to equation", "conclusion"),
           "visual reasoning",
           diagram_policy="Graphs and diagrams are the primary board content."),
        _m("problem_solving", "Problem-solving techniques",
           "Approach unfamiliar problems by classifying, choosing a strategy and evaluating alternatives.",
           ("classify the problem", "extract information", "choose strategy", "justify", "solve", "alternatives"),
           "strategy selection"),
    ),
)

_PHYSICS = SubjectTemplate(
    "physics_engineering", "Physics and Engineering",
    board_strategy="Separate the given data, the equation and the substitution; label every quantity with its unit.",
    diagram_policy="Prefer free-body diagrams, circuits, vectors and process sketches.",
    calculation_policy="Work symbolically first, substitute with units, and check dimensional consistency.",
    interaction_policy="Ask for the knowns/unknowns before writing equations when the student can supply them.",
    qwen_rules="Reject any step that drops units or violates an established law.",
    grok_delivery="Measured, clear delivery; say units aloud and slow down on the equation.",
    assessment_policy="End with a sanity check: magnitude, direction and units.",
    restrictions=("Never invent experimental data.",),
    methodologies=(
        _m("numerical", "Numerical problem solving",
           "Known quantities, required quantity, equations, substitution, units, answer.",
           ("knowns", "required", "equation", "substitute", "solve", "units and check"),
           "exact numerical working"),
        _m("conceptual", "Conceptual physics",
           "Explain the physical principle and cause-effect relationship.",
           ("phenomenon", "principle", "cause and effect", "example", "edge case"),
           "physical intuition"),
        _m("visual", "Visual demonstrations",
           "Use diagrams, vectors, forces and circuits to make the physics visible.",
           ("sketch", "label", "vectors", "explain", "predict"),
           "visual explanation",
           diagram_policy="Diagrams are the main teaching tool; keep them labeled."),
        _m("experimental", "Experimental / scientific approach",
           "Hypothesis, variables, procedure, observations and conclusion.",
           ("hypothesis", "variables", "procedure", "observations", "analysis", "conclusion"),
           "scientific method"),
        _m("engineering", "Engineering applications",
           "Connect theory to a real system, constraints and design choices.",
           ("system", "requirements", "theory", "design choice", "trade-off", "verification"),
           "applied design"),
        _m("derivation", "Mathematical derivation",
           "Establish an equation from assumptions and explain each mathematical move.",
           ("assumptions", "starting law", "algebra", "result", "sanity check"),
           "derivation rigor"),
    ),
)

_BIOLOGY = SubjectTemplate(
    "biology", "Biology and Life Sciences",
    board_strategy="Use short labeled lists, process arrows and comparison tables; never force calculations.",
    diagram_policy="Labeled structures, process sequences and comparative tables are encouraged.",
    calculation_policy="Only when the syllabus genuinely needs it (e.g. genetics ratios); otherwise explain qualitatively.",
    interaction_policy="Ask the student to name a structure/step before revealing the label.",
    qwen_rules="Keep biological terminology accurate; distinguish structure from function.",
    grok_delivery="Warm, narrative delivery with precise terms; spell new terms once.",
    assessment_policy="Use compare/contrast and label-the-process checks.",
    restrictions=("No invented experimental evidence.",),
    methodologies=(
        _m("anatomy", "Structural anatomy", "Structures, locations and functions.",
           ("structure", "location", "function", "relationship", "check"), "structure-function"),
        _m("processes", "Biological processes", "Ordered process from trigger to outcome.",
           ("trigger", "sequence", "regulation", "outcome"), "process order"),
        _m("classification", "Classification and comparison", "Group and compare by defining features.",
           ("feature matrix", "groups", "differences", "example"), "comparison"),
        _m("diagram_learning", "Diagram-based learning", "Build and label a diagram, then read it.",
           ("draw", "label", "explain labels", "recall"), "visual recall",
           diagram_policy="Always produce a labeled diagram when one clarifies the structure."),
        _m("molecular", "Molecular and cellular biology", "Molecules, cells and interactions.",
           ("molecule", "interaction", "pathway", "effect"), "molecular mechanism"),
        _m("lab", "Laboratory / experimental approach", "Variables, controls, observations and conclusions.",
           ("aim", "variables", "controls", "observations", "conclusion"), "experimental design"),
    ),
)

_CHEMISTRY = SubjectTemplate(
    "chemistry", "Chemistry",
    board_strategy="Balance and annotate equations; keep states, charges and units visible.",
    diagram_policy="Use molecular structures, reaction schemes and apparatus sketches when relevant.",
    calculation_policy="Moles/mass/concentration working must show units and the balanced equation.",
    interaction_policy="Ask the student to predict a product or balance an equation first.",
    qwen_rules="Never leave an unbalanced equation; validate stoichiometry.",
    grok_delivery="Precise delivery; name each species and state clearly.",
    assessment_policy="Check with one balancing/stoichiometry item.",
    restrictions=("Do not invent lab safety procedures for a specific school.",),
    methodologies=(
        _m("calculations", "Chemical calculations", "Moles, mass, concentration and yields.",
           ("equation", "moles", "ratio", "calculate", "units"), "stoichiometry"),
        _m("mechanisms", "Reaction mechanisms", "Electron flow and intermediates.",
           ("reactants", "attack", "intermediate", "product"), "mechanism arrows",
           diagram_policy="Show curly-arrow mechanisms on the board."),
        _m("conceptual", "Conceptual chemistry", "Bonding, energy and structure ideas.",
           ("observation", "model", "why", "example"), "chemical intuition"),
        _m("structures", "Molecular structures", "Shapes, bonding and representations.",
           ("draw", "geometry", "bonding", "properties"), "structure representation"),
        _m("lab", "Laboratory approach", "Procedure, observations and safety.",
           ("aim", "apparatus", "procedure", "observations", "conclusion"), "practical chemistry"),
        _m("equations", "Chemical equations and balancing", "Write, balance and read equations.",
           ("formula", "balance", "states", "interpret"), "equation accuracy"),
    ),
)

_CS = SubjectTemplate(
    "computer_science", "Computer Science",
    board_strategy="Use short code lines, trace tables and box-and-arrow diagrams; one idea per call.",
    diagram_policy="Architecture and data-structure diagrams when they clarify.",
    calculation_policy="Complexity analysis must be explicit about the input size.",
    interaction_policy="Ask the student to predict output or the next line before running.",
    qwen_rules="Code on the board must be syntactically valid in the stated language.",
    grok_delivery="Read code line by line, naming variables; say symbols such as 'equals'.",
    assessment_policy="Finish with a small trace or edge case.",
    restrictions=("Never invent APIs that do not exist.",),
    methodologies=(
        _m("conceptual", "Conceptual explanation", "Explain a CS idea clearly.",
           ("idea", "model", "example", "edge case"), "mental model"),
        _m("walkthrough", "Programming walkthrough", "Build a program line by line.",
           ("spec", "skeleton", "code", "trace", "test"), "coding"),
        _m("debugging", "Code debugging", "Diagnose a bug from evidence.",
           ("symptom", "hypothesis", "reproduce", "fix", "verify"), "debugging"),
        _m("algorithms", "Algorithms and data structures", "Invariant, operations and complexity.",
           ("problem", "structure", "invariant", "complexity", "example"), "algorithm design"),
        _m("architecture", "System architecture", "Components, interfaces and trade-offs.",
           ("requirements", "components", "interfaces", "trade-offs"), "systems thinking"),
        _m("implementation", "Practical implementation", "Ship a working piece of code.",
           ("setup", "code", "run", "test", "refine"), "practical coding"),
    ),
)

_HISTORY = SubjectTemplate(
    "history", "History",
    board_strategy="Use timelines, dated short notes, cause/effect arrows and comparison columns.",
    diagram_policy="Timelines and relationship diagrams; no unnecessary math.",
    calculation_policy="Not applicable; never force numerical working.",
    interaction_policy="Ask the student to place an event or predict a consequence first.",
    qwen_rules="Distinguish dates, actors, causes and consequences; flag contested claims.",
    grok_delivery="Narrative, vivid but precise delivery; emphasize chronology.",
    assessment_policy="Use source-based short questions.",
    restrictions=("Never invent a source or quotation.",),
    methodologies=(
        _m("chronological", "Chronological teaching", "Teach in order with a timeline.",
           ("timeline", "event", "actor", "significance"), "chronology"),
        _m("context", "Historical context", "Explain the setting and constraints.",
           ("setting", "forces", "actors", "meaning"), "context"),
        _m("cause_effect", "Cause and effect", "Trace causes to consequences.",
           ("cause", "mechanism", "effect", "evidence"), "causal reasoning"),
        _m("comparative", "Comparative historical analysis", "Compare periods/cases by criteria.",
           ("criteria", "case A", "case B", "similarity", "difference"), "comparison"),
        _m("sources", "Primary-source analysis", "Interrogate a source.",
           ("provenance", "content", "context", "reliability", "use"), "source analysis"),
    ),
)

_GEOGRAPHY = SubjectTemplate(
    "geography", "Geography",
    board_strategy="Use maps, labeled sketches, process chains and short spatial notes.",
    diagram_policy="Maps and cross-sections are primary tools.",
    calculation_policy="Keep any scale/distance arithmetic simple and unit-explicit.",
    interaction_policy="Ask the student to locate or order a feature first.",
    qwen_rules="Respect scale, direction and regional accuracy.",
    grok_delivery="Spatial language ('north of', 'upstream'), slow and clear.",
    assessment_policy="Use map interpretation and short 'explain' prompts.",
    restrictions=("Do not invent country statistics.",),
    methodologies=(
        _m("maps", "Map-based learning", "Read and annotate maps.",
           ("locate", "features", "patterns", "explain"), "map literacy"),
        _m("physical", "Physical geography", "Landforms, climate and processes.",
           ("process", "landform", "evidence", "example"), "earth processes"),
        _m("human", "Human geography", "People, place and spatial organisation.",
           ("phenomenon", "factors", "case study", "evaluate"), "human patterns"),
        _m("environmental", "Environmental processes", "Cycles and human-environment interaction.",
           ("cycle", "drivers", "impacts", "responses"), "environmental systems"),
        _m("spatial", "Spatial analysis", "Analyse distributions and relationships.",
           ("distribution", "pattern", "explanation", "conclusion"), "spatial reasoning"),
    ),
)

_ECONOMICS = SubjectTemplate(
    "economics", "Economics",
    board_strategy="Use labeled graphs with shifted curves, short definitions and worked numbers.",
    diagram_policy="Supply/demand and other economic graphs are encouraged when relevant.",
    calculation_policy="Show formulas, substitutions and units; distinguish real from nominal.",
    interaction_policy="Ask the student to predict a curve shift before drawing it.",
    qwen_rules="Every graph needs labeled axes and the shift mechanism.",
    grok_delivery="Clear, measured delivery; state the assumption behind each model.",
    assessment_policy="Use one short policy/evaluation question.",
    restrictions=("Always state ceteris paribus assumptions.",),
    methodologies=(
        _m("theory", "Economic theory", "Explain a model and its assumptions.",
           ("assumptions", "model", "prediction", "limitations"), "theory"),
        _m("numerical_graphical", "Numerical and graphical analysis", "Compute and plot.",
           ("data", "graph", "calculate", "interpret"), "analysis"),
        _m("real_world", "Real-world applications", "Apply theory to an event.",
           ("event", "model", "explain", "evaluate"), "application"),
        _m("case_study", "Case-study analysis", "Analyse one case in depth.",
           ("case", "facts", "analysis", "judgement"), "case reasoning"),
        _m("policy", "Policy evaluation", "Evaluate a policy with criteria.",
           ("policy", "mechanism", "evidence", "trade-offs", "judgement"), "policy reasoning"),
    ),
)

_ACCOUNTING = SubjectTemplate(
    "accounting", "Accounting",
    board_strategy="Align debits/credits in a table; keep dates, accounts and amounts on one line.",
    diagram_policy="Use T-accounts and statement layouts rather than decorative diagrams.",
    calculation_policy="Every amount must be double-checked; show the equation and the operating steps.",
    interaction_policy="Ask the student for the next debit/credit before writing it.",
    qwen_rules="Balance must be preserved after every transaction.",
    grok_delivery="Precise, unhurried delivery; say 'debit' and 'credit' explicitly.",
    assessment_policy="Finish with one transaction to classify.",
    restrictions=("Do not give jurisdiction-specific tax advice.",),
    methodologies=(
        _m("calculations", "Step-by-step calculations", "Worked accounting arithmetic.",
           ("given", "formula", "substitute", "result"), "calculation"),
        _m("statements", "Financial statement preparation", "Build a statement line by line.",
           ("data", "classify", "structure", "statement", "check"), "statement craft"),
        _m("transactions", "Transaction analysis", "Analyse each transaction.",
           ("transaction", "accounts", "debit/credit", "effect"), "double entry"),
        _m("principles", "Accounting principles", "Why the rules exist.",
           ("principle", "example", "consequence"), "principles"),
        _m("exercises", "Practical exercises", "Practice with feedback.",
           ("exercise", "attempt", "feedback", "redo"), "practice"),
    ),
)

_LITERATURE = SubjectTemplate(
    "literature", "Literature",
    board_strategy="Use short quotations with references, structure maps and comparison columns.",
    diagram_policy="No diagrams unless a structural map genuinely helps.",
    calculation_policy="Not applicable.",
    interaction_policy="Ask for the student's reading of a line before offering the analysis.",
    qwen_rules="Quotations must be accurate; distinguish text from interpretation.",
    grok_delivery="Expressive, measured delivery; quote slowly and attribute clearly.",
    assessment_policy="Use one short analytical paragraph prompt.",
    restrictions=("Never invent quotations.",),
    methodologies=(
        _m("textual", "Textual analysis", "Close reading of the text.",
           ("extract", "observe", "interpret", "support"), "close reading"),
        _m("devices", "Literary devices", "Identify and explain devices.",
           ("device", "example", "effect", "purpose"), "technique"),
        _m("context", "Historical and cultural context", "Situate the text.",
           ("context", "text", "link", "caution"), "context"),
        _m("comparative", "Comparative analysis", "Compare texts/themes.",
           ("criteria", "text A", "text B", "synthesis"), "comparison"),
        _m("essay", "Essay development", "Plan, argue and support.",
           ("thesis", "arguments", "evidence", "structure"), "essay craft"),
    ),
)

SUBJECTS: tuple[SubjectTemplate, ...] = (
    _MATH, _PHYSICS, _BIOLOGY, _CHEMISTRY, _CS,
    _HISTORY, _GEOGRAPHY, _ECONOMICS, _ACCOUNTING, _LITERATURE,
)
SUBJECTS_BY_CODE: dict[str, SubjectTemplate] = {s.code: s for s in SUBJECTS}

OBJECTIVES: dict[str, dict[str, Any]] = {
    "learn_topic": {
        "name": "Learn a topic",
        "description": "Understand a topic progressively with a roadmap and checks.",
        "modes": [],
    },
    "solve_question": {
        "name": "Solve a particular question",
        "description": "Work on one specific problem or question.",
        "modes": [
            {"code": "understand", "name": "Understand the question"},
            {"code": "guided", "name": "Guided solution"},
            {"code": "worked", "name": "Complete worked solution"},
            {"code": "exam", "name": "Examination approach"},
            {"code": "check", "name": "Check my solution"},
        ],
    },
    "exam_prep": {
        "name": "Prepare for examinations",
        "description": "Prioritise examinable content, practice and common mistakes.",
        "modes": [],
    },
}


#: Structural board rules per subject. These are constraints, not the primary
#: teaching operation: a biology lesson may still write prose, a maths lesson
#: may still draw a diagram.
_SUBJECT_BOARD_POLICY: dict[str, dict[str, Any]] = {
    "history": {"allow_equations": False},
    "literature": {"allow_equations": False},
    "biology": {"require_diagram_labels": True},
    "geography": {"require_diagram_labels": True},
    "chemistry": {"require_diagram_labels": True},
    "physics_engineering": {"require_diagram_labels": True},
}
_DEFAULT_BOARD_POLICY: dict[str, Any] = {
    "allow_equations": True,
    "require_diagram_labels": False,
}


def _build_profile(subject: SubjectTemplate, method: Methodology) -> TeachingProfile:
    data: dict[str, Any] = {
        "board_strategy": subject.board_strategy,
        "diagram_policy": subject.diagram_policy,
        "calculation_policy": subject.calculation_policy,
        "interaction_policy": subject.interaction_policy,
        "qwen_rules": subject.qwen_rules,
        "grok_delivery": subject.grok_delivery,
        "assessment_policy": subject.assessment_policy,
    }
    data.update(method.overrides)
    base_id = f"{subject.code}.{method.code}"
    return TeachingProfile(
        id=base_id,
        version=REGISTRY_VERSION,
        subject_category=subject.code,
        methodology=method.code,
        name=method.name,
        description=method.description,
        teaching_pattern=method.pattern,
        board_strategy=f"{data['board_strategy']} Focus: {method.focus}.",
        diagram_policy=str(data["diagram_policy"]),
        calculation_policy=str(data["calculation_policy"]),
        interaction_policy=str(data["interaction_policy"]),
        qwen_rules=str(data["qwen_rules"]),
        grok_delivery=str(data["grok_delivery"]),
        assessment_policy=str(data["assessment_policy"]),
        board_policy={
            **_DEFAULT_BOARD_POLICY,
            **_SUBJECT_BOARD_POLICY.get(subject.code, {}),
            **dict(method.overrides.get("board_policy") or {}),
        },
        restrictions=tuple(subject.restrictions),
    )


#: Active profile for the board operation being executed (set by the voice layer
#: from the lesson's immutable snapshot; never from client input).
current_teaching_profile: contextvars.ContextVar[TeachingProfile | None] = (
    contextvars.ContextVar("clasrum_current_teaching_profile", default=None)
)

PROFILES: dict[str, TeachingProfile] = {
    f"{subject.code}.{method.code}": _build_profile(subject, method)
    for subject in SUBJECTS
    for method in subject.methodologies
}

LEGACY_PROFILE = TeachingProfile(
    id=LEGACY_PROFILE_ID,
    version=LEGACY_PROFILE_VERSION,
    subject_category="general",
    methodology="legacy",
    name="Legacy classroom",
    description="Fallback for lessons created before teaching profiles existed.",
    teaching_pattern=("introduce", "teach", "check", "adapt"),
    board_strategy="Use the existing blackboard rules; keep the board sparse.",
    diagram_policy="Diagram only when it clarifies.",
    calculation_policy="Show working when the subject needs it.",
    interaction_policy="Ask and wait after questions.",
    qwen_rules="Preserve the original content.",
    grok_delivery="Warm, slow, clear delivery.",
    assessment_policy="Check understanding informally.",
    restrictions=(),
)


def resolve(
    subject_category: str | None,
    methodology: str | None,
) -> TeachingProfile:
    """Exact match -> subject default -> global default -> never crash."""
    subject = SUBJECTS_BY_CODE.get((subject_category or "").strip().lower())
    if subject is None and subject_category:
        # Accept a plain subject name ("mathematics", "history", ...).
        for candidate in SUBJECTS:
            if candidate.name.lower() == subject_category.strip().lower():
                subject = candidate
                break
    if subject is None:
        subject = _MATH
    if methodology:
        profile = PROFILES.get(f"{subject.code}.{methodology.strip().lower()}")
        if profile is not None:
            return profile
    profile = PROFILES.get(f"{subject.code}.{DEFAULT_METHODOLOGY}")
    if profile is not None:
        return profile
    first = subject.methodologies[0]
    return PROFILES[f"{subject.code}.{first.code}"]


def profile_for_lesson(metadata: dict[str, Any] | None) -> TeachingProfile:
    """Restore the snapshotted profile of a saved lesson (or the legacy one)."""
    data = (metadata or {}).get("teaching_profile")
    if not isinstance(data, dict):
        return LEGACY_PROFILE
    snapshot = data.get("snapshot")
    if isinstance(snapshot, dict) and snapshot.get("id"):
        try:
            return TeachingProfile(
                id=str(snapshot["id"]),
                version=int(snapshot.get("version") or 0),
                subject_category=str(snapshot.get("subject_category") or ""),
                methodology=str(snapshot.get("methodology") or ""),
                name=str(snapshot.get("name") or ""),
                description=str(snapshot.get("description") or ""),
                teaching_pattern=tuple(snapshot.get("teaching_pattern") or ()),
                board_strategy=str(snapshot.get("board_strategy") or ""),
                diagram_policy=str(snapshot.get("diagram_policy") or ""),
                calculation_policy=str(snapshot.get("calculation_policy") or ""),
                interaction_policy=str(snapshot.get("interaction_policy") or ""),
                qwen_rules=str(snapshot.get("qwen_rules") or ""),
                grok_delivery=str(snapshot.get("grok_delivery") or ""),
                assessment_policy=str(snapshot.get("assessment_policy") or ""),
                board_policy=dict(snapshot.get("board_policy") or {}),
                restrictions=tuple(snapshot.get("restrictions") or ()),
            )
        except (TypeError, ValueError):
            return LEGACY_PROFILE
    return resolve(
        str(data.get("subject_category") or ""),
        str(data.get("methodology") or ""),
    )


def lesson_profile_metadata(
    subject_category: str | None,
    methodology: str | None,
    objective: str | None,
    objective_mode: str | None = None,
) -> dict[str, Any]:
    """Immutable lesson snapshot: id, version, resolved config and objective."""
    profile = resolve(subject_category, methodology)
    objective_code = objective if objective in OBJECTIVES else "learn_topic"
    modes = {m["code"] for m in OBJECTIVES[objective_code]["modes"]}
    mode = objective_mode if objective_mode in modes else (next(iter(modes)) if modes else None)
    return {
        "teaching_profile": {
            "id": profile.id,
            "version": profile.version,
            "subject_category": profile.subject_category,
            "methodology": profile.methodology,
            "objective": objective_code,
            "objective_mode": mode,
            "snapshot": profile.snapshot(),
        }
    }


def objective_for_lesson(metadata: dict[str, Any] | None) -> tuple[str, str | None]:
    data = ((metadata or {}).get("teaching_profile") or {})
    objective = str(data.get("objective") or "learn_topic")
    if objective not in OBJECTIVES:
        objective = "learn_topic"
    mode = data.get("objective_mode")
    return objective, (str(mode) if mode else None)


def catalog() -> dict[str, Any]:
    return {
        "version": REGISTRY_VERSION,
        "subjects": [
            {
                "code": subject.code,
                "name": subject.name,
                "methodologies": [
                    {"code": m.code, "name": m.name, "description": m.description}
                    for m in subject.methodologies
                ],
            }
            for subject in SUBJECTS
        ],
        "objectives": [
            {"code": code, "name": value["name"], "description": value["description"], "modes": value["modes"]}
            for code, value in OBJECTIVES.items()
        ],
        "default_profile": PROFILES[f"{DEFAULT_SUBJECT}.{DEFAULT_METHODOLOGY}"].id,
        "legacy_profile": LEGACY_PROFILE.id,
    }


__all__ = [
    "LEGACY_PROFILE",
    "LEGACY_PROFILE_ID",
    "OBJECTIVES",
    "PROFILES",
    "REGISTRY_VERSION",
    "SUBJECTS",
    "SUBJECTS_BY_CODE",
    "TeachingProfile",
    "current_teaching_profile",
    "catalog",
    "lesson_profile_metadata",
    "objective_for_lesson",
    "profile_for_lesson",
    "resolve",
]

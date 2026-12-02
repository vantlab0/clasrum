"""Topic-library API: per-student courses + topics (no hardcoded data).

Everything is ownership-scoped to the authenticated student. Ordering is
preserved (``order_index``), pagination supported, search optional server-side.
"""
from __future__ import annotations

from fastapi import APIRouter, Query
from pydantic import Field
from sqlalchemy import func, select

from app.contracts.dtos import WireModel
from app.core import errors
from app.core.deps import CurrentStudent, DbSession
from app.db.models import Course, CourseTopic

router = APIRouter(prefix="/courses", tags=["courses"])


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


class CourseSummary(WireModel):
    id: str
    title: str
    subject: str | None = None
    description: str | None = None
    artwork_url: str | None = None
    order_index: int = 0
    topic_count: int = 0
    created_at: str | None = None


class CourseDetail(CourseSummary):
    pass


class CourseListResponse(WireModel):
    items: list[CourseSummary] = Field(default_factory=list)
    total: int = 0
    limit: int = 50
    offset: int = 0


class CreateCourseRequest(WireModel):
    title: str = Field(min_length=1, max_length=500)
    subject: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=4000)
    artwork_url: str | None = Field(default=None, max_length=1000)
    order_index: int = 0


class CourseTopicDto(WireModel):
    id: str
    course_id: str
    title: str
    description: str | None = None
    order_index: int = 0


class TopicListResponse(WireModel):
    items: list[CourseTopicDto] = Field(default_factory=list)
    total: int = 0
    limit: int = 50
    offset: int = 0


class CreateTopicRequest(WireModel):
    title: str = Field(min_length=1, max_length=500)
    description: str | None = Field(default=None, max_length=4000)
    order_index: int = 0


# ---------------------------------------------------------------------------
# courses
# ---------------------------------------------------------------------------


def _course_summary(course: Course, topic_count: int) -> CourseSummary:
    return CourseSummary(
        id=course.id, title=course.title, subject=course.subject,
        description=course.description, artwork_url=course.artwork_url,
        order_index=int(course.order_index or 0), topic_count=topic_count,
        created_at=course.created_at.isoformat() if course.created_at else None,
    )


async def _topic_count(db: DbSession, course_id: str) -> int:
    return int((await db.execute(
        select(func.count(CourseTopic.id)).where(CourseTopic.course_id == course_id)
    )).scalar_one())


async def _owned_course(course_id: str, student_id: str, db: DbSession) -> Course:
    course = await db.get(Course, course_id)
    if course is None:
        raise errors.not_found("Course not found")
    if course.student_id != student_id:
        raise errors.forbidden("Course belongs to another student")
    return course


@router.get("", response_model=CourseListResponse)
async def list_courses(
    student: CurrentStudent,
    db: DbSession,
    q: str | None = Query(default=None, description="Filter by title substring"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> CourseListResponse:
    conditions = [Course.student_id == student.id]
    if q:
        conditions.append(Course.title.ilike(f"%{q.strip()}%"))
    total = (await db.execute(select(func.count(Course.id)).where(*conditions))).scalar_one()
    rows = (await db.execute(
        select(Course).where(*conditions)
        .order_by(Course.order_index.asc(), Course.created_at.asc(), Course.title.asc())
        .limit(limit).offset(offset)
    )).scalars().all()
    items = [_course_summary(c, await _topic_count(db, c.id)) for c in rows]
    return CourseListResponse(items=items, total=int(total), limit=limit, offset=offset)


@router.post("", response_model=CourseSummary, status_code=201)
async def create_course(
    payload: CreateCourseRequest, student: CurrentStudent, db: DbSession
) -> CourseSummary:
    course = Course(
        student_id=student.id, title=payload.title.strip(),
        subject=payload.subject, description=payload.description,
        artwork_url=payload.artwork_url, order_index=payload.order_index,
    )
    db.add(course)
    await db.flush()
    return _course_summary(course, 0)


@router.get("/{course_id}", response_model=CourseDetail)
async def get_course(course_id: str, student: CurrentStudent, db: DbSession) -> CourseDetail:
    course = await _owned_course(course_id, student.id, db)
    count = await _topic_count(db, course.id)
    return CourseDetail(**_course_summary(course, count).model_dump())


# ---------------------------------------------------------------------------
# topics
# ---------------------------------------------------------------------------


@router.get("/{course_id}/topics", response_model=TopicListResponse)
async def list_topics(
    course_id: str,
    student: CurrentStudent,
    db: DbSession,
    q: str | None = Query(default=None, description="Filter by title substring"),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> TopicListResponse:
    course = await _owned_course(course_id, student.id, db)
    conditions = [CourseTopic.course_id == course.id]
    if q:
        conditions.append(CourseTopic.title.ilike(f"%{q.strip()}%"))
    total = (await db.execute(select(func.count(CourseTopic.id)).where(*conditions))).scalar_one()
    rows = (await db.execute(
        select(CourseTopic).where(*conditions)
        .order_by(CourseTopic.order_index.asc(), CourseTopic.title.asc())
        .limit(limit).offset(offset)
    )).scalars().all()
    items = [CourseTopicDto(
        id=t.id, course_id=t.course_id, title=t.title,
        description=t.description, order_index=int(t.order_index or 0),
    ) for t in rows]
    return TopicListResponse(items=items, total=int(total), limit=limit, offset=offset)


@router.post("/{course_id}/topics", response_model=CourseTopicDto, status_code=201)
async def create_topic(
    course_id: str, payload: CreateTopicRequest, student: CurrentStudent, db: DbSession
) -> CourseTopicDto:
    course = await _owned_course(course_id, student.id, db)
    topic = CourseTopic(
        course_id=course.id, title=payload.title.strip(),
        description=payload.description, order_index=payload.order_index,
    )
    db.add(topic)
    await db.flush()
    return CourseTopicDto(
        id=topic.id, course_id=topic.course_id, title=topic.title,
        description=topic.description, order_index=int(topic.order_index or 0),
    )

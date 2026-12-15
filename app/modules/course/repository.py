import uuid
from typing import Sequence

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.base_repository import BaseRepository
from app.common.pagination import PaginationParams
from app.modules.course.access_entity import UserCourseAccess
from app.modules.course.dto import CourseFilterParams, CourseManageFilterParams, CourseProgressStatusEnum
from app.modules.course.entity import Course, CourseCatalog, CourseItem, CourseSection
from app.modules.course.instructor_entity import CourseInstructor


class CourseRepository(BaseRepository[Course]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, Course)

    async def get_by_slug(self, slug: str) -> Course | None:
        stmt = self._base_select().where(Course.slug == slug)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_many_by_ids(self, course_ids: Sequence[uuid.UUID]) -> Sequence[Course]:
        if not course_ids:
            return []
        stmt = self._base_select().where(Course.id.in_(course_ids))
        return (await self.session.execute(stmt)).scalars().all()

    async def sum_estimated_minutes_by_course(self, course_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, int]:
        if not course_ids:
            return {}
        stmt = (
            select(CourseSection.course_id, func.coalesce(func.sum(CourseItem.estimated_minutes), 0))
            .select_from(CourseItem)
            .join(CourseSection, CourseItem.section_id == CourseSection.id)
            .where(
                CourseSection.course_id.in_(course_ids),
                CourseItem.deleted_at.is_(None),
                CourseSection.deleted_at.is_(None),
                CourseItem.revision_id.is_(None),
                CourseSection.revision_id.is_(None),
            )
            .group_by(CourseSection.course_id)
        )
        rows = (await self.session.execute(stmt)).all()
        return {row[0]: int(row[1]) for row in rows}

    def _apply_filters(self, stmt, filters: CourseFilterParams | None, catalog_categories: list[str] | None = None):
        if filters is None:
            if catalog_categories is not None:
                stmt = stmt.where(Course.category.in_(catalog_categories))
            return stmt
        if filters.category is not None:
            stmt = stmt.where(Course.category == filters.category)
        if filters.level is not None:
            stmt = stmt.where(Course.level == filters.level)
        if filters.is_free is not None:
            stmt = stmt.where(Course.is_free == filters.is_free)
        if filters.search is not None:
            term = f"%{filters.search}%"
            stmt = stmt.where(or_(Course.title.ilike(term), Course.description.ilike(term)))
        if getattr(filters, "instructor_id", None) is not None:
            co_instructor_stmt = select(CourseInstructor.course_id).where(
                CourseInstructor.user_id == filters.instructor_id
            )
            stmt = stmt.where(
                or_(Course.instructor_id == filters.instructor_id, Course.id.in_(co_instructor_stmt))
            )
        if getattr(filters, "instructor_name", None) is not None:
            name_term = f"%{filters.instructor_name}%"
            name_match_stmt = select(CourseInstructor.course_id).where(
                CourseInstructor.name.ilike(name_term)
            )
            stmt = stmt.where(Course.id.in_(name_match_stmt))
        if catalog_categories is not None:
            stmt = stmt.where(Course.category.in_(catalog_categories))
        return stmt

    async def list_published(
        self, pagination: PaginationParams, filters: CourseFilterParams | None = None, catalog_categories: list[str] | None = None
    ) -> tuple[Sequence[Course], int]:
        stmt = self._base_select().where(Course.publicly_listed())
        stmt = self._apply_filters(stmt, filters, catalog_categories)

        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = (await self.session.execute(count_stmt)).scalar_one()

        # Courses people can take now come before the ones still being prepared.
        stmt = stmt.order_by(Course.is_coming_soon, Course.created_at, Course.id)
        stmt = stmt.offset(pagination.offset).limit(pagination.limit)
        items = (await self.session.execute(stmt)).scalars().all()
        return items, total

    async def count_by_published_status(self) -> tuple[int, int]:
        """Returns (published_count, draft_count)."""
        stmt = select(Course.is_published, func.count()).where(Course.deleted_at.is_(None)).group_by(Course.is_published)
        counts = {is_published: count for is_published, count in (await self.session.execute(stmt)).all()}
        return counts.get(True, 0), counts.get(False, 0)

    async def list_top_enrolled(self, limit: int) -> Sequence[tuple[Course, int]]:
        """Published courses ranked by active enrollment count, most-enrolled first."""
        stmt = (
            select(Course, func.count(UserCourseAccess.id).label("enrollment_count"))
            .join(UserCourseAccess, UserCourseAccess.course_id == Course.id)
            .where(Course.deleted_at.is_(None), Course.is_published.is_(True))
            .group_by(Course.id)
            .order_by(func.count(UserCourseAccess.id).desc())
            .limit(limit)
        )
        return (await self.session.execute(stmt)).all()

    async def list_manage(
        self,
        pagination: PaginationParams,
        filters: CourseManageFilterParams | None = None,
        instructor_id: uuid.UUID | None = None,
        catalog_categories: list[str] | None = None,
        extra_course_ids: Sequence[uuid.UUID] | None = None,
    ) -> tuple[Sequence[Course], int]:
        stmt = self._base_select()
        if instructor_id is not None:
            if extra_course_ids:
                stmt = stmt.where(or_(Course.instructor_id == instructor_id, Course.id.in_(extra_course_ids)))
            else:
                stmt = stmt.where(Course.instructor_id == instructor_id)
        stmt = self._apply_filters(stmt, filters, catalog_categories)
        if filters is not None and filters.is_published is not None:
            stmt = stmt.where(Course.is_published == filters.is_published)

        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = (await self.session.execute(count_stmt)).scalar_one()

        stmt = stmt.offset(pagination.offset).limit(pagination.limit)
        items = (await self.session.execute(stmt)).scalars().all()
        return items, total

    def _enrolled_select(self, user_id: uuid.UUID):
        """A learner's courses (deleted ones excluded) with their progress row, if any.
        Both the list and the tab counts start here, so they always agree."""
        from app.modules.course.access_entity import UserCourseAccess
        from app.modules.learning.entity import UserCourseProgress

        return (
            self._base_select()
            .join(UserCourseAccess, UserCourseAccess.course_id == Course.id)
            .outerjoin(
                UserCourseProgress,
                (UserCourseProgress.course_id == Course.id) & (UserCourseProgress.user_id == user_id),
            )
            .where(UserCourseAccess.user_id == user_id)
        )

    @staticmethod
    def _progress_condition(status: CourseProgressStatusEnum):
        from app.modules.learning.entity import UserCourseProgress

        # No progress row yet means not started.
        completed = func.coalesce(UserCourseProgress.is_completed, False)
        percent = func.coalesce(UserCourseProgress.progress_percent, 0)
        if status == CourseProgressStatusEnum.COMPLETED:
            return completed.is_(True)
        if status == CourseProgressStatusEnum.IN_PROGRESS:
            return completed.is_(False) & (percent > 0)
        return completed.is_(False) & (percent <= 0)

    async def enrolled_summary(self, user_id: uuid.UUID) -> tuple[dict[CourseProgressStatusEnum, int], float]:
        """How many of a learner's courses are in each progress state, and their
        average progress percentage."""
        from app.modules.learning.entity import UserCourseProgress

        columns = [func.count().filter(self._progress_condition(status)) for status in CourseProgressStatusEnum]
        stmt = self._enrolled_select(user_id).with_only_columns(
            *columns, func.avg(func.coalesce(UserCourseProgress.progress_percent, 0))
        )
        *counts, average = (await self.session.execute(stmt)).one()
        return dict(zip(CourseProgressStatusEnum, counts)), float(average or 0)

    async def list_enrolled(
        self,
        user_id: uuid.UUID,
        pagination: PaginationParams,
        search: str | None = None,
        status: CourseProgressStatusEnum | None = None,
    ) -> tuple[Sequence[Course], int]:
        from app.modules.course.access_entity import UserCourseAccess
        from app.modules.learning.entity import UserCourseProgress

        stmt = self._enrolled_select(user_id)
        if search:
            term = f"%{search}%"
            name_match_stmt = select(CourseInstructor.course_id).where(CourseInstructor.name.ilike(term))
            stmt = stmt.where(
                or_(Course.title.ilike(term), Course.description.ilike(term), Course.id.in_(name_match_stmt))
            )

        if status is not None:
            stmt = stmt.where(self._progress_condition(status))

        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = (await self.session.execute(count_stmt)).scalar_one()

        # A fixed order, or a course could repeat on one page and be missing from the next.
        stmt = stmt.order_by(
            UserCourseProgress.last_accessed_at.desc().nullslast(), UserCourseAccess.created_at.desc(), Course.id
        )
        stmt = stmt.offset(pagination.offset).limit(pagination.limit)
        items = (await self.session.execute(stmt)).scalars().all()
        return items, total

    async def list_recent(self, pagination: PaginationParams) -> tuple[Sequence[Course], int]:
        stmt = (
            self._base_select()
            .where(Course.publicly_listed())
            .order_by(Course.created_at.desc())
        )

        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = (await self.session.execute(count_stmt)).scalar_one()

        stmt = stmt.offset(pagination.offset).limit(pagination.limit)
        items = (await self.session.execute(stmt)).scalars().all()
        return items, total

    def _bookmarked_select(self, user_id: uuid.UUID):
        """Saved courses the learner can still open: listed publicly, or already theirs."""
        from app.modules.course.access_entity import UserCourseAccess
        from app.modules.course.bookmark_entity import CourseBookmark

        owned = select(UserCourseAccess.course_id).where(UserCourseAccess.user_id == user_id)
        return (
            self._base_select()
            .join(CourseBookmark, CourseBookmark.course_id == Course.id)
            .where(CourseBookmark.user_id == user_id, or_(Course.publicly_listed(), Course.id.in_(owned)))
        )

    async def count_bookmarked(self, user_id: uuid.UUID) -> int:
        stmt = select(func.count()).select_from(self._bookmarked_select(user_id).subquery())
        return (await self.session.execute(stmt)).scalar_one()

    async def list_bookmarked(
        self, user_id: uuid.UUID, pagination: PaginationParams
    ) -> tuple[Sequence[Course], int]:
        from app.modules.course.bookmark_entity import CourseBookmark

        stmt = self._bookmarked_select(user_id).order_by(CourseBookmark.created_at.desc(), Course.id)
        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = (await self.session.execute(count_stmt)).scalar_one()

        stmt = stmt.offset(pagination.offset).limit(pagination.limit)
        items = (await self.session.execute(stmt)).scalars().all()
        return items, total

    async def set_featured(self, course_ids: list[uuid.UUID]) -> None:
        from sqlalchemy import update
        # Reset all featured courses
        await self.session.execute(
            update(Course).values(is_featured=False, featured_order=None)
        )
        # Set featured courses in order
        for idx, cid in enumerate(course_ids):
            await self.session.execute(
                update(Course)
                .where(Course.id == cid)
                .values(is_featured=True, featured_order=idx)
            )

    async def list_featured(self, pagination: PaginationParams) -> tuple[Sequence[Course], int]:
        stmt = self._base_select().where(Course.is_featured.is_(True), Course.publicly_listed()).order_by(Course.featured_order.asc())
        
        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = (await self.session.execute(count_stmt)).scalar_one()

        stmt = stmt.offset(pagination.offset).limit(pagination.limit)
        items = (await self.session.execute(stmt)).scalars().all()
        return items, total

class CourseCatalogRepository(BaseRepository[CourseCatalog]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, CourseCatalog)

    async def get_by_slug(self, slug: str) -> CourseCatalog | None:
        stmt = self._base_select().where(CourseCatalog.slug == slug)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()


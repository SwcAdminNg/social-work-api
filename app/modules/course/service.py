import uuid
from datetime import datetime, timezone
from typing import Sequence

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.avatar import build_initials_avatar_url
from app.common.duration import format_estimated_duration
from app.common.pagination import PaginationParams
from app.common.slug import ensure_unique_slug, slugify
from app.core.storage import get_r2_client
from app.core.cache import get_cache, set_cache, delete_cache
from app.modules.course.dto import (
    CourseCreateDTO,
    CourseFilterParams,
    CourseInstructorInputDTO,
    CourseInstructorReadDTO,
    CourseManageFilterParams,
    CourseProgressStatusEnum,
    CourseReadDTO,
    CourseThumbnailUploadRequest,
    CourseThumbnailUploadResponse,
    CourseUpdateDTO,
    CourseCatalogCreateDTO,
    CourseCatalogUpdateDTO,
    CourseCatalogUpdateDTO,
    PublicCourseCatalogReadDTO,
)
from app.modules.community.entity import Community, CommunityTypeEnum
from app.modules.course.entity import Course, CourseAccessModeEnum, CourseItem, CourseSection, CourseCatalog
from app.modules.course.instructor_entity import CourseInstructor
from app.modules.course.repository import CourseRepository, CourseCatalogRepository
from app.modules.user.entity import User, UserTypeEnum

# Fields on the create/update DTOs that don't map to a Course column - handled
# separately (instructors -> course_instructors table).
_NON_COLUMN_FIELDS = {
    "instructors",
    "estimated_total_minutes",
    "estimated_duration",
    "is_bookmarked",
    "is_enrolled",
    "is_completed",
    "progress_status",
    "has_new_content",
}


def _course_from_cache(data: dict) -> Course:
    """Cached courses are JSON, so ids and dates come back as text. Parsing them
    through the DTO restores real types (an id that is a string never matches a
    learner's enrolments) and fills in fields added since the entry was cached."""
    return Course(**CourseReadDTO.model_validate(data).model_dump(exclude=_NON_COLUMN_FIELDS))


class CourseService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = CourseRepository(session)

    async def ensure_can_manage(self, course: Course, user: User) -> None:
        # EDIT_DRAFT_CONTENT for this course: the owning instructor and admins
        # implicitly (same as before governance), plus anyone granted a role such
        # as Content Developer or Course Lead for it (see governance permissions).
        from app.modules.governance.permission_service import PermissionService
        from app.modules.governance.permissions import PermissionEnum

        await PermissionService(self.session).ensure(
            user, PermissionEnum.EDIT_DRAFT_CONTENT, course, "You do not manage this course"
        )

    async def ensure_course_viewable(self, course: Course, user: User | None) -> None:
        """Blocks viewing a SCHEDULED course entirely outside its access window (a
        Coming Soon course only shows its announcement, so it stays viewable). Admins and the course's instructors (owner or credited co-instructor) always
        bypass the block so they can preview/manage the course at any time."""
        if course.access_mode != CourseAccessModeEnum.SCHEDULED or course.is_coming_soon:
            return

        if user is not None:
            if user.user_type == UserTypeEnum.ADMIN or course.instructor_id == user.id:
                return
            co_instructor_stmt = select(func.count()).select_from(CourseInstructor).where(
                CourseInstructor.course_id == course.id, CourseInstructor.user_id == user.id
            )
            if (await self.session.execute(co_instructor_stmt)).scalar_one() > 0:
                return

        now = datetime.now(timezone.utc)
        if course.access_start_date and now < course.access_start_date:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This course has not started yet")
        if course.access_end_date and now > course.access_end_date:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This course's access window has ended")

    async def create(self, payload: CourseCreateDTO, instructor: User) -> Course:
        from app.modules.governance.permission_service import PermissionService
        from app.modules.governance.permissions import PermissionEnum

        await PermissionService(self.session).ensure(
            instructor, PermissionEnum.CREATE_CONTENT, None, "You can't create courses"
        )
        slug = await ensure_unique_slug(self.session, Course, slugify(payload.title))
        course = Course(
            **payload.model_dump(exclude=_NON_COLUMN_FIELDS), slug=slug, instructor_id=instructor.id
        )
        await self.repository.create(course)
        await self._replace_instructors(course, payload.instructors, instructor)
        # Every course is automatically a community for its enrollees/instructors -
        # create it eagerly here (same transaction) rather than lazily on first
        # access, so nothing that touches "this course's community" ever needs to
        # handle a missing row / race a concurrent get-or-create.
        self.session.add(Community(type=CommunityTypeEnum.COURSE, course_id=course.id, name=course.title))
        await self.session.commit()
        return course

    async def _replace_instructors(
        self,
        course: Course,
        instructors: list[CourseInstructorInputDTO] | None,
        default_owner: User,
    ) -> None:
        await self.session.execute(
            CourseInstructor.__table__.delete().where(CourseInstructor.course_id == course.id)
        )
        entries = instructors if instructors else [
            CourseInstructorInputDTO(
                user_id=default_owner.id, name=f"{default_owner.first_name} {default_owner.last_name}"
            )
        ]
        for idx, entry in enumerate(entries):
            self.session.add(
                CourseInstructor(course_id=course.id, user_id=entry.user_id, name=entry.name, order_index=idx)
            )
        await self.session.flush()

    async def get_instructors_map(
        self, course_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, list[CourseInstructorReadDTO]]:
        if not course_ids:
            return {}
        stmt = (
            select(CourseInstructor, User.profile_picture_url)
            .outerjoin(User, User.id == CourseInstructor.user_id)
            .where(CourseInstructor.course_id.in_(course_ids), CourseInstructor.deleted_at.is_(None))
            .order_by(CourseInstructor.order_index.asc())
        )
        rows = (await self.session.execute(stmt)).all()
        result: dict[uuid.UUID, list[CourseInstructorReadDTO]] = {}
        for row, user_picture_url in rows:
            picture_url = user_picture_url or build_initials_avatar_url(row.name)
            result.setdefault(row.course_id, []).append(
                CourseInstructorReadDTO(
                    user_id=row.user_id, name=row.name, profile_picture_url=picture_url, is_guest=row.is_guest
                )
            )
        return result

    async def get_progress_map(self, user: User, course_ids: Sequence[uuid.UUID]):
        """Only returns an entry for courses the user is actually enrolled in -
        courses missing from the result should be treated as "not enrolled"
        (as opposed to NOT_STARTED, which means enrolled but untouched)."""
        if not course_ids:
            return {}
        from app.modules.course.access_entity import UserCourseAccess
        from app.modules.learning.entity import UserCourseProgress

        access_stmt = select(UserCourseAccess.course_id).where(
            UserCourseAccess.user_id == user.id, UserCourseAccess.course_id.in_(course_ids)
        )
        enrolled_ids = set((await self.session.execute(access_stmt)).scalars().all())
        if not enrolled_ids:
            return {}

        progress_stmt = select(UserCourseProgress).where(
            UserCourseProgress.user_id == user.id, UserCourseProgress.course_id.in_(enrolled_ids)
        )
        progress_by_course = {
            p.course_id: p for p in (await self.session.execute(progress_stmt)).scalars().all()
        }
        # Every enrolled id gets an entry, even with no progress row yet (None) -
        # distinguishes "enrolled but untouched" from "not enrolled at all".
        return {cid: progress_by_course.get(cid) for cid in enrolled_ids}

    async def attach_progress_status(self, dtos, user: User) -> None:
        """Sets `progress_status`, `is_completed`, and `has_new_content` on each
        CourseReadDTO (or subclass) in place. `has_new_content` compares the course's
        `content_updated_at` (already populated on the dto) against this user's
        `UserCourseProgress.last_accessed_at` - true means there's curriculum
        content added since they were last in the course."""
        if not dtos:
            return
        progress_map = await self.get_progress_map(user, [dto.id for dto in dtos])
        for dto in dtos:
            if dto.id not in progress_map:
                continue
            progress = progress_map[dto.id]
            if progress and progress.is_completed:
                dto.progress_status = CourseProgressStatusEnum.COMPLETED
                dto.is_completed = True
            elif progress and progress.progress_percent > 0:
                dto.progress_status = CourseProgressStatusEnum.IN_PROGRESS
            else:
                dto.progress_status = CourseProgressStatusEnum.NOT_STARTED

            # Fall back to enrollment time when they've never visited - content
            # that predates enrollment isn't "new", it's just the course.
            last_seen = (progress.last_accessed_at or progress.created_at) if progress else None
            dto.has_new_content = bool(
                dto.content_updated_at is not None and last_seen is not None and dto.content_updated_at > last_seen
            )

    async def attach_instructors(self, dtos) -> None:
        """Mutates a list of CourseReadDTO/PublicCourseReadDTO in place, filling
        their `instructors` field. Always queried live (never cached) so instructor
        credits stay fresh regardless of the course-level cache TTL."""
        if not dtos:
            return
        instructors_map = await self.get_instructors_map([dto.id for dto in dtos])
        for dto in dtos:
            dto.instructors = instructors_map.get(dto.id, [])

    async def attach_estimated_time(self, dtos) -> None:
        """Mutates a list of CourseReadDTO/PublicCourseReadDTO in place, filling
        `estimated_total_minutes`/`estimated_duration` from the sum of each item's
        `estimated_minutes`. Always queried live (never cached), same as
        `attach_instructors`, so it stays accurate as curriculum items change."""
        if not dtos:
            return
        totals = await self.repository.sum_estimated_minutes_by_course([dto.id for dto in dtos])
        for dto in dtos:
            total = totals.get(dto.id, 0)
            dto.estimated_total_minutes = total or None
            dto.estimated_duration = format_estimated_duration(total) if total else None

    async def list_published(
        self, pagination: PaginationParams, filters: CourseFilterParams | None = None
    ) -> tuple[Sequence[Course], int]:
        filter_parts = []
        if filters:
            if filters.category: filter_parts.append(f"cat_{filters.category.value if hasattr(filters.category, 'value') else filters.category}")
            if filters.level: filter_parts.append(f"lvl_{filters.level.value if hasattr(filters.level, 'value') else filters.level}")
            if filters.is_free is not None: filter_parts.append(f"free_{filters.is_free}")
            if filters.search: filter_parts.append(f"search_{filters.search}")
            if hasattr(filters, 'catalog') and filters.catalog: filter_parts.append(f"catalog_{filters.catalog}")
            if getattr(filters, 'instructor_id', None): filter_parts.append(f"instr_{filters.instructor_id}")
            if getattr(filters, 'instructor_name', None): filter_parts.append(f"instrname_{filters.instructor_name}")
            
        filters_key = ":".join(filter_parts) if filter_parts else "all"
        cache_key = f"courses:published:page_{pagination.page}:size_{pagination.page_size}:filters_{filters_key}"
        
        cached_data = await get_cache(cache_key)
        if cached_data:
            items = [_course_from_cache(item) for item in cached_data['items']]
            return items, cached_data['total']

        catalog_categories = None
        if filters and hasattr(filters, 'catalog') and filters.catalog:
            catalog_repo = CourseCatalogRepository(self.session)
            catalog = await catalog_repo.get_by_slug(filters.catalog)
            if catalog:
                catalog_categories = catalog.categories
            else:
                return [], 0 # If catalog not found, return empty
                
        items, total = await self.repository.list_published(pagination, filters, catalog_categories)
        
        from app.modules.course.dto import CourseReadDTO
        serializable_items = [
            CourseReadDTO.model_validate(item).model_dump(mode='json', exclude=_NON_COLUMN_FIELDS)
            for item in items
        ]
        await set_cache(cache_key, {'items': serializable_items, 'total': total}, expire=1200)
        
        return items, total

    async def list_enrolled(
        self,
        current_user: User,
        pagination: PaginationParams,
        search: str | None = None,
        status: CourseProgressStatusEnum | None = None,
    ) -> tuple[Sequence[Course], int]:
        return await self.repository.list_enrolled(current_user.id, pagination, search, status)

    async def list_recent_courses(self, pagination: PaginationParams) -> tuple[Sequence[Course], int]:
        cache_key = f"courses:recent:page_{pagination.page}:size_{pagination.page_size}"
        cached_data = await get_cache(cache_key)
        if cached_data:
            items = [_course_from_cache(item) for item in cached_data['items']]
            return items, cached_data['total']

        items, total = await self.repository.list_recent(pagination)

        from app.modules.course.dto import CourseReadDTO
        serializable_items = [
            CourseReadDTO.model_validate(item).model_dump(mode='json', exclude=_NON_COLUMN_FIELDS)
            for item in items
        ]
        await set_cache(cache_key, {'items': serializable_items, 'total': total}, expire=300)

        return items, total

    async def list_manage(
        self, pagination: PaginationParams, filters: CourseManageFilterParams, current_user: User
    ) -> tuple[Sequence[Course], int]:
        from app.modules.governance.permission_service import PermissionService
        from app.modules.governance.permissions import PermissionEnum

        # A platform-wide draft editor (admins, or anyone with a global grant) sees
        # every course; everyone else sees courses they own plus any course they
        # hold a course-scoped editing role on.
        permissions = PermissionService(self.session)
        if await permissions.has(current_user, PermissionEnum.EDIT_DRAFT_CONTENT):
            return await self.repository.list_manage(pagination, filters, None)
        scoped_ids = await permissions.course_ids_with_permission(current_user, PermissionEnum.EDIT_DRAFT_CONTENT)
        return await self.repository.list_manage(pagination, filters, current_user.id, extra_course_ids=scoped_ids)

    async def get_by_slug_published(self, slug: str) -> Course:
        cache_key = f"course:slug:{slug}"
        cached_course = await get_cache(cache_key)
        if cached_course:
            return _course_from_cache(cached_course)

        course = await self.repository.get_by_slug(slug)
        if course is None or not (course.is_published or course.is_coming_soon):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Course not found")
            
        # Serialize for cache using its schema model
        from app.modules.course.dto import CourseReadDTO
        await set_cache(
            cache_key,
            CourseReadDTO.model_validate(course).model_dump(mode='json', exclude=_NON_COLUMN_FIELDS),
            expire=900,
        )
        
        return course

    async def get_by_id(self, id: uuid.UUID) -> Course:
        course = await self.repository.get_by_id(id)
        if course is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Course not found")
        return course

    async def get_for_manage(self, id: uuid.UUID, current_user: User) -> Course:
        course = await self.repository.get_by_id(id)
        if course is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Course not found")
        await self.ensure_can_manage(course, current_user)
        return course

    async def update(self, id: uuid.UUID, payload: CourseUpdateDTO, current_user: User) -> Course:
        from app.modules.governance.draft_service import DraftService
        from app.modules.governance.tree import ACADEMIC_COURSE_FIELDS

        course = await self.get_for_manage(id, current_user)
        update_data = payload.model_dump(exclude_unset=True, exclude=_NON_COLUMN_FIELDS)
        # Academic fields (title, description, learning outcomes, ...) of a
        # published course go to its working copy for review; operational ones
        # (price, access window, ...) still apply immediately.
        academic = {k: v for k, v in update_data.items() if k in ACADEMIC_COURSE_FIELDS}
        for field, value in update_data.items():
            if field not in academic:
                setattr(course, field, value)
        if academic:
            await DraftService(self.session).stage_course_changes(course, academic, current_user)
        await self.repository.update(course)

        if "instructors" in payload.model_fields_set and payload.instructors is not None:
            await self._replace_instructors(course, payload.instructors, current_user)

        await self.session.commit()

        await delete_cache(f"course:slug:{course.slug}")
        await delete_cache("courses:*")
        await delete_cache("course_catalogs:public")

        return course

    async def _ensure_owner_or_publisher(self, course: Course, user: User, message: str) -> None:
        """Editing rights alone (e.g. a Content Developer) don't allow changing what
        the public sees: only the owning instructor or a holder of PUBLISH_CONTENT (admins)."""
        if course.instructor_id == user.id:
            return
        from app.modules.governance.permission_service import PermissionService
        from app.modules.governance.permissions import PermissionEnum

        await PermissionService(self.session).ensure(user, PermissionEnum.PUBLISH_CONTENT, course, message)

    async def set_coming_soon(self, id: uuid.UUID, is_coming_soon: bool, current_user: User) -> Course:
        """Show an unfinished course publicly as "Coming Soon", or stop doing so.
        Needs no curriculum items and no review: no lessons are shown."""
        from app.modules.governance.audit_service import AuditEntityTypeEnum, AuditService
        from app.modules.governance.enums import CourseLifecycleEnum
        from app.modules.governance.revision_service import invalidate_course_cache

        course = await self.get_for_manage(id, current_user)
        await self._ensure_owner_or_publisher(
            course, current_user, "Only the course owner or a publisher can mark this course as Coming Soon"
        )
        if is_coming_soon and course.governance_status == CourseLifecycleEnum.ARCHIVED:
            raise HTTPException(status.HTTP_409_CONFLICT, "Reinstate this course before marking it as Coming Soon")
        if course.is_coming_soon != is_coming_soon:
            course.is_coming_soon = is_coming_soon
            AuditService(self.session).record(
                actor_id=current_user.id,
                action="COMING_SOON_ON" if is_coming_soon else "COMING_SOON_OFF",
                entity_type=AuditEntityTypeEnum.COURSE,
                entity_id=course.id,
                course_id=course.id,
                version_label=course.current_version_label,
            )
            await self.repository.update(course)
            await self.session.commit()
        await invalidate_course_cache(course)
        return course

    async def set_published(self, id: uuid.UUID, is_published: bool, current_user: User) -> Course:
        from app.core.config import settings

        if settings.content_governance_enabled:
            return await self._set_published_governed(id, is_published, current_user)

        course = await self.get_for_manage(id, current_user)
        await self._ensure_owner_or_publisher(
            course, current_user, "Only the course owner or a publisher can publish this course"
        )
        if is_published:
            item_count_stmt = (
                select(func.count())
                .select_from(CourseItem)
                .join(CourseSection, CourseItem.section_id == CourseSection.id)
                .where(CourseSection.course_id == course.id, CourseItem.deleted_at.is_(None))
            )
            item_count = (await self.session.execute(item_count_stmt)).scalar_one()
            if item_count == 0:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    "Course must have at least one curriculum item before publishing",
                )
        # The label ends when the course is released, and an unpublished course is
        # taken off the site completely. Re-publishing a live course keeps it.
        if course.is_published != is_published:
            course.is_coming_soon = False
        course.is_published = is_published
        # Governance off: the old toggle, but history still accrues - each
        # publish with changed content becomes a new course version.
        from app.modules.governance.version_service import VersionService

        versions = VersionService(self.session)
        versions.record_legacy_lifecycle(course, current_user, is_published)
        if is_published:
            await versions.record_legacy_publish(course, current_user)
        await self.repository.update(course)
        await self.session.commit()
        
        await delete_cache(f"course:slug:{course.slug}")
        await delete_cache("courses:*")
        await delete_cache("course_catalogs:public")
        await delete_cache("home:stats")
        
        return course

    async def _set_published_governed(self, id: uuid.UUID, is_published: bool, current_user: User) -> Course:
        """With governance on, the old publish toggle maps onto the workflow:
        publishing publishes the open revision only once it is READY_TO_PUBLISH
        (never bypassing review); unpublishing archives the course."""
        from app.modules.governance.draft_service import DraftService
        from app.modules.governance.enums import ContentStatusEnum
        from app.modules.governance.revision_service import RevisionService

        course = await self.get_by_id(id)
        revisions = RevisionService(self.session)
        if not is_published:
            return await revisions.archive(course.id, None, current_user)

        revision = await DraftService(self.session).get_open_revision(course.id)
        if revision is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Nothing to publish: submit the course for review first (content governance is enabled)",
            )
        if revision.status != ContentStatusEnum.READY_TO_PUBLISH:
            stage = revision.current_stage.value if revision.current_stage else None
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"Revision {revision.id} is {revision.status.value}"
                + (f", waiting on {stage}" if stage else "")
                + " - it can be published once every required approval is in",
            )
        await revisions.publish(revision.id, current_user)
        await self.session.refresh(course)
        return course

    async def delete(self, id: uuid.UUID, current_user: User) -> None:
        course = await self.get_for_manage(id, current_user)
        await self.repository.soft_delete(course, current_user.id)
        await self.session.commit()
        
        await delete_cache(f"course:slug:{course.slug}")
        await delete_cache("courses:*")
        await delete_cache("course_catalogs:public")
        await delete_cache("home:stats")

    async def generate_thumbnail_upload_url(
        self, course_id: uuid.UUID, payload: CourseThumbnailUploadRequest, current_user: User
    ) -> CourseThumbnailUploadResponse:
        course = await self.get_for_manage(course_id, current_user)
        r2_client = get_r2_client()

        # The previous image is never deleted: the new one isn't uploaded yet, and
        # cached pages keep pointing at the old address for a while.
        thumbnail_key = r2_client.build_thumbnail_key(course.id, payload.file_name)
        upload_url = r2_client.generate_upload_url(thumbnail_key, payload.content_type)
        
        public_url = r2_client.get_public_url(thumbnail_key)
        if payload.activate:
            course.thumbnail_url = public_url
            await self.repository.update(course)
            await self.session.commit()
            await delete_cache(f"course:slug:{course.slug}")
            await delete_cache("courses:*")

        return CourseThumbnailUploadResponse(upload_url=upload_url, thumbnail_url=public_url)

    async def check_course_access(self, course_id: uuid.UUID, user: User) -> bool:
        from app.modules.course.access_entity import UserCourseAccess
        from app.modules.payment.entity import UserSubscription
        from datetime import datetime, timezone

        # 1. Direct access check
        direct_access_stmt = select(func.count()).select_from(UserCourseAccess).where(
            UserCourseAccess.user_id == user.id, UserCourseAccess.course_id == course_id
        )
        direct_access = (await self.session.execute(direct_access_stmt)).scalar_one()
        if direct_access > 0:
            return True
            
        course = await self.repository.get_by_id(course_id)
        if not course or course.is_exclusive or course.is_coming_soon:
            return False

        # 2. Subscription access check
        now = datetime.now(timezone.utc)
        sub_stmt = select(func.count()).select_from(UserSubscription).where(
            UserSubscription.user_id == user.id,
            UserSubscription.is_active.is_(True),
            UserSubscription.start_date <= now,
            UserSubscription.end_date >= now
        )
        sub_count = (await self.session.execute(sub_stmt)).scalar_one()
        return sub_count > 0

    async def get_course_access_details(self, user: User, course_ids: Sequence[uuid.UUID]) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
        if not course_ids:
            return set(), set()
            
        from app.modules.course.access_entity import UserCourseAccess
        from app.modules.payment.entity import UserSubscription
        from datetime import datetime, timezone

        has_sub = False
        now = datetime.now(timezone.utc)
        sub_stmt = select(func.count()).select_from(UserSubscription).where(
            UserSubscription.user_id == user.id,
            UserSubscription.is_active.is_(True),
            UserSubscription.start_date <= now,
            UserSubscription.end_date >= now
        )
        if (await self.session.execute(sub_stmt)).scalar_one() > 0:
            has_sub = True

        enrolled = set()
        accessible = set()
        
        access_stmt = select(UserCourseAccess.course_id).where(
            UserCourseAccess.user_id == user.id, UserCourseAccess.course_id.in_(course_ids)
        )
        enrolled.update((await self.session.execute(access_stmt)).scalars().all())
        accessible.update(enrolled)

        if has_sub:
            stmt = select(Course.id).where(
                Course.id.in_(course_ids), Course.is_exclusive.is_(False), Course.is_coming_soon.is_(False)
            )
            accessible.update((await self.session.execute(stmt)).scalars().all())
        
        return enrolled, accessible

    async def get_bookmark_ids(self, user: User, course_ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
        if not course_ids:
            return set()
        from app.modules.course.bookmark_entity import CourseBookmark

        stmt = select(CourseBookmark.course_id).where(
            CourseBookmark.user_id == user.id, CourseBookmark.course_id.in_(course_ids)
        )
        return set((await self.session.execute(stmt)).scalars().all())

    async def add_bookmark(self, user: User, course_id: uuid.UUID) -> None:
        from app.modules.course.bookmark_entity import CourseBookmark

        await self.get_by_id(course_id)  # 404s if the course doesn't exist

        existing_stmt = select(func.count()).select_from(CourseBookmark).where(
            CourseBookmark.user_id == user.id, CourseBookmark.course_id == course_id
        )
        if (await self.session.execute(existing_stmt)).scalar_one() > 0:
            return

        self.session.add(CourseBookmark(user_id=user.id, course_id=course_id))
        await self.session.commit()

    async def remove_bookmark(self, user: User, course_id: uuid.UUID) -> None:
        from app.modules.course.bookmark_entity import CourseBookmark

        stmt = select(CourseBookmark).where(
            CourseBookmark.user_id == user.id, CourseBookmark.course_id == course_id
        )
        bookmark = (await self.session.execute(stmt)).scalar_one_or_none()
        if bookmark is None:
            return
        await self.session.delete(bookmark)
        await self.session.commit()

    async def list_bookmarked(
        self, current_user: User, pagination: PaginationParams
    ) -> tuple[Sequence[Course], int]:
        return await self.repository.list_bookmarked(current_user.id, pagination)

    async def set_featured_courses(self, course_ids: list[uuid.UUID], current_user: User) -> None:
        if current_user.user_type != UserTypeEnum.ADMIN:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admins can set featured courses")
        await self.repository.set_featured(course_ids)
        await self.session.commit()
        await delete_cache("courses:featured:*")

    async def list_featured_courses(self, pagination: PaginationParams) -> tuple[Sequence[Course], int]:
        cache_key = f"courses:featured:page_{pagination.page}:size_{pagination.page_size}"
        cached_data = await get_cache(cache_key)
        if cached_data:
            items = [_course_from_cache(item) for item in cached_data['items']]
            return items, cached_data['total']

        items, total = await self.repository.list_featured(pagination)
        
        # Cache serialization
        from app.modules.course.dto import CourseReadDTO
        serializable_items = [
            CourseReadDTO.model_validate(item).model_dump(mode='json', exclude=_NON_COLUMN_FIELDS)
            for item in items
        ]
        await set_cache(cache_key, {'items': serializable_items, 'total': total}, expire=1800)
        
        return items, total

class CourseCatalogService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = CourseCatalogRepository(session)

    async def _assert_name_available(self, name: str, exclude_id: uuid.UUID | None = None) -> None:
        stmt = select(CourseCatalog.id).where(
            func.lower(CourseCatalog.name) == name.strip().lower(), CourseCatalog.deleted_at.is_(None)
        )
        if exclude_id is not None:
            stmt = stmt.where(CourseCatalog.id != exclude_id)
        if (await self.session.execute(stmt)).first() is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, f'A catalog named "{name.strip()}" already exists')

    async def create(self, payload: CourseCatalogCreateDTO) -> CourseCatalog:
        name = payload.name.strip()
        await self._assert_name_available(name)
        slug = await ensure_unique_slug(self.session, CourseCatalog, slugify(name))
        catalog = CourseCatalog(
            name=name,
            slug=slug,
            categories=payload.categories,
            icon_name=(payload.icon_name or "").strip() or None,
            description=(payload.description or "").strip() or None,
        )
        await self.repository.create(catalog)
        await self.session.commit()
        await delete_cache("course_catalogs:public")
        return catalog

    async def _get_or_404(self, catalog_id: uuid.UUID) -> CourseCatalog:
        catalog = await self.repository.get_by_id(catalog_id)
        if catalog is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Catalog not found")
        return catalog

    async def update(self, catalog_id: uuid.UUID, payload: CourseCatalogUpdateDTO) -> CourseCatalog:
        """Partial update. The slug is deliberately left alone on rename: the student site
        links to catalogs by slug, so changing it would break bookmarks and shared links."""
        catalog = await self._get_or_404(catalog_id)
        changes = payload.model_dump(exclude_unset=True)

        if "name" in changes:
            name = (changes["name"] or "").strip()
            if not name:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "A catalog needs a name")
            await self._assert_name_available(name, exclude_id=catalog.id)
            catalog.name = name
        if "categories" in changes:
            if not changes["categories"]:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Select at least one category")
            catalog.categories = list(dict.fromkeys(changes["categories"]))
        if "icon_name" in changes:
            catalog.icon_name = (changes["icon_name"] or "").strip() or None
        if "description" in changes:
            catalog.description = (changes["description"] or "").strip() or None

        await self.repository.update(catalog)
        await self.session.commit()
        await delete_cache("course_catalogs:public")
        return catalog

    async def delete(self, catalog_id: uuid.UUID, actor_id: uuid.UUID | None = None) -> None:
        """Soft-delete. A catalog only *groups* categories, so no course is touched:
        they stay published and reachable by category."""
        catalog = await self._get_or_404(catalog_id)
        await self.repository.soft_delete(catalog, actor_id)
        await self.session.commit()
        await delete_cache("course_catalogs:public")

    async def list_catalogs_public(self) -> list[PublicCourseCatalogReadDTO]:
        cache_key = "course_catalogs:public"
        cached_catalogs = await get_cache(cache_key)
        if cached_catalogs:
            return [PublicCourseCatalogReadDTO(**catalog) for catalog in cached_catalogs]

        stmt_catalogs = (
            select(CourseCatalog).where(CourseCatalog.deleted_at.is_(None)).order_by(CourseCatalog.name)
        )
        catalogs = (await self.session.execute(stmt_catalogs)).scalars().all()
        
        stmt = (
            select(Course.category, func.count(Course.id))
            .where(Course.publicly_listed(), Course.deleted_at.is_(None))
            .group_by(Course.category)
        )
        counts = (await self.session.execute(stmt)).all()
        count_map = {row[0].name if hasattr(row[0], 'name') else row[0]: row[1] for row in counts}

        dtos = []
        for catalog in catalogs:
            total_courses = sum(count_map.get(cat.name if hasattr(cat, 'name') else cat, 0) for cat in catalog.categories)
            dtos.append(
                PublicCourseCatalogReadDTO(
                    id=catalog.id,
                    created_at=catalog.created_at,
                    updated_at=catalog.updated_at,
                    name=catalog.name,
                    slug=catalog.slug,
                    categories=catalog.categories,
                    icon_name=catalog.icon_name,
                    description=catalog.description,
                    total_courses=total_courses
                )
            )
            
        serializable_catalogs = [catalog.model_dump(mode='json') for catalog in dtos]
        await set_cache(cache_key, serializable_catalogs, expire=3600)
        
        return dtos

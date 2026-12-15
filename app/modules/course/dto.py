import enum
import uuid
from datetime import datetime

from fastapi import Query
from pydantic import Field, model_validator

from app.common.base_dto import AuditDTO, BaseDTO, CreateDTO, UpdateDTO
from app.modules.course.entity import CourseAccessModeEnum, CourseCategoryEnum, CourseLevelEnum
from pydantic import BaseModel
from app.modules.governance.enums import CourseLifecycleEnum


class CourseProgressStatusEnum(str, enum.Enum):
    NOT_STARTED = "NOT_STARTED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"


class CourseInstructorInputDTO(CreateDTO):
    user_id: uuid.UUID | None = None
    name: str = Field(min_length=1, max_length=255)


class CourseInstructorReadDTO(BaseDTO):
    user_id: uuid.UUID | None = None
    name: str
    profile_picture_url: str | None = None
    is_guest: bool = False


class _TimedAccessValidatorMixin:
    @model_validator(mode="after")
    def _validate_access_window(self):
        access_mode = getattr(self, "access_mode", None)
        start = getattr(self, "access_start_date", None)
        end = getattr(self, "access_end_date", None)

        if access_mode == CourseAccessModeEnum.SCHEDULED:
            if start is None or end is None:
                raise ValueError(
                    "access_start_date and access_end_date are required when access_mode is SCHEDULED"
                )
            if end <= start:
                raise ValueError("access_end_date must be after access_start_date")
        return self


class CourseCreateDTO(CreateDTO, _TimedAccessValidatorMixin):
    title: str = Field(min_length=1, max_length=255)
    description: str = Field(min_length=1)
    prerequisite: str | None = None
    level: CourseLevelEnum
    what_you_will_learn: list[str] = Field(default_factory=list)
    category: CourseCategoryEnum
    material_includes: list[str] = Field(default_factory=list)
    requirements: list[str] = Field(default_factory=list)
    is_free: bool = True
    price: float | None = Field(default=None, ge=0)
    thumbnail_url: str | None = Field(default=None, max_length=1000)
    is_exclusive: bool = False
    instructors: list[CourseInstructorInputDTO] | None = Field(
        default=None,
        description="Instructors credited on this course. Defaults to the creating "
        "admin/instructor when omitted.",
    )
    access_mode: CourseAccessModeEnum = CourseAccessModeEnum.SELF_PACED
    access_start_date: datetime | None = None
    access_end_date: datetime | None = None
    certificate_enabled: bool = Field(
        default=False,
        description="Whether completing this course can earn a certificate. Leave off for "
        "courses that are continuously updated rather than a fixed, completable body of content.",
    )
    certificate_pass_mark_percentage: int = Field(
        default=70,
        ge=0,
        le=100,
        description="Overall score (average of the student's best score on every assessment in the "
        "course) a student must reach to earn the certificate.",
    )


class CourseUpdateDTO(UpdateDTO, _TimedAccessValidatorMixin):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, min_length=1)
    prerequisite: str | None = None
    level: CourseLevelEnum | None = None
    what_you_will_learn: list[str] | None = None
    category: CourseCategoryEnum | None = None
    material_includes: list[str] | None = None
    requirements: list[str] | None = None
    is_free: bool | None = None
    price: float | None = Field(default=None, ge=0)
    thumbnail_url: str | None = Field(default=None, max_length=1000)
    is_exclusive: bool | None = None
    instructors: list[CourseInstructorInputDTO] | None = None
    access_mode: CourseAccessModeEnum | None = None
    access_start_date: datetime | None = None
    access_end_date: datetime | None = None
    certificate_enabled: bool | None = None
    certificate_pass_mark_percentage: int | None = Field(default=None, ge=0, le=100)

    @model_validator(mode="after")
    def _validate_access_window(self):
        # Only enforce when the caller is actually touching access fields - a PATCH
        # payload that doesn't mention any of them shouldn't be forced to re-validate
        # against a SELF_PACED default it never asked for.
        touched = any(
            f in self.model_fields_set for f in ("access_mode", "access_start_date", "access_end_date")
        )
        if not touched:
            return self
        if self.access_mode == CourseAccessModeEnum.SCHEDULED:
            if self.access_start_date is None or self.access_end_date is None:
                raise ValueError(
                    "access_start_date and access_end_date are required when access_mode is SCHEDULED"
                )
            if self.access_end_date <= self.access_start_date:
                raise ValueError("access_end_date must be after access_start_date")
        return self


class CourseReadDTO(AuditDTO):
    title: str
    slug: str
    description: str
    prerequisite: str | None
    level: CourseLevelEnum
    what_you_will_learn: list[str]
    category: CourseCategoryEnum
    material_includes: list[str]
    requirements: list[str]
    is_free: bool
    price: float | None
    thumbnail_url: str | None
    instructor_id: uuid.UUID
    is_published: bool
    is_coming_soon: bool = Field(
        default=False,
        description="Listed publicly as \"Coming Soon\": visible, but closed to enrolment and purchase.",
    )
    is_exclusive: bool
    is_featured: bool
    featured_order: int | None
    average_rating: float
    total_reviews: int
    access_mode: CourseAccessModeEnum
    access_start_date: datetime | None = None
    access_end_date: datetime | None = None
    certificate_enabled: bool
    certificate_pass_mark_percentage: int = 70
    # Content governance lifecycle (DRAFT/PUBLISHED/ARCHIVED) and the published
    # version learners currently see - see app/modules/governance.
    governance_status: CourseLifecycleEnum | None = None
    current_version_label: str | None = None
    instructors: list[CourseInstructorReadDTO] = Field(default_factory=list)
    estimated_total_minutes: int | None = Field(
        default=None,
        description="Sum of estimated_minutes across the course's curriculum items. Null when "
        "no item has an estimate set.",
    )
    estimated_duration: str | None = Field(
        default=None,
        description="Human-friendly rendering of estimated_total_minutes, auto-scaled to "
        "hours/days/weeks (e.g. '45 mins', '2 hrs 15 mins', '3 days 4 hrs', '1 week 2 days'). "
        "Null when estimated_total_minutes is null.",
    )
    is_bookmarked: bool = False
    is_enrolled: bool = False
    is_completed: bool = Field(
        default=False,
        description="True when the current user has completed this course. Always false when "
        "not authenticated or not enrolled - mirrors `progress_status == COMPLETED` but as a "
        "plain boolean for frontends that just need a completion check (e.g. to show 'View "
        "Course' instead of 'Enroll').",
    )
    progress_status: CourseProgressStatusEnum | None = Field(
        default=None,
        description="The current user's progress on this course. Only set when the "
        "user is authenticated and enrolled; null otherwise.",
    )
    content_updated_at: datetime | None = Field(
        default=None,
        description="When a curriculum item was last added to this course. Null if "
        "nothing's been added since the course was created.",
    )
    has_new_content: bool = Field(
        default=False,
        description="True when `content_updated_at` is more recent than this user's "
        "last visit to the course (their `UserCourseProgress.last_accessed_at`) - i.e. "
        "there's material here they haven't seen yet. Only meaningful (can be true) "
        "when the user is enrolled; always false otherwise.",
    )

class SetFeaturedCoursesDTO(BaseModel):
    course_ids: list[uuid.UUID]


class CourseCatalogCreateDTO(CreateDTO):
    name: str = Field(min_length=1, max_length=255)
    categories: list[CourseCategoryEnum] = Field(default_factory=list)
    icon_name: str | None = Field(default=None, max_length=255)
    description: str | None = None


class CourseCatalogUpdateDTO(UpdateDTO):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    categories: list[CourseCategoryEnum] | None = None
    icon_name: str | None = Field(default=None, max_length=255)
    description: str | None = None


class CourseCatalogReadDTO(AuditDTO):
    name: str
    slug: str
    categories: list[CourseCategoryEnum]
    icon_name: str | None
    description: str | None


class PublicCourseCatalogReadDTO(CourseCatalogReadDTO):
    total_courses: int = 0


class PublicCourseReadDTO(CourseReadDTO):
    has_access: bool = False



class EnrolledCourseFilterParams:
    """Filters for the current user's enrolled-courses listing."""

    def __init__(
        self,
        search: str | None = Query(
            None, description="Search by course title/description or instructor name"
        ),
        status: CourseProgressStatusEnum | None = Query(
            None, description="Filter by progress status: NOT_STARTED, IN_PROGRESS, or COMPLETED"
        ),
    ) -> None:
        self.search = search
        self.status = status


class CourseFilterParams:
    """Public listing filters - always scoped to published courses by the service."""

    def __init__(
        self,
        category: CourseCategoryEnum | None = Query(None, description="Filter by category"),
        level: CourseLevelEnum | None = Query(None, description="Filter by level"),
        is_free: bool | None = Query(None, description="Filter by free/paid"),
        search: str | None = Query(None, description="Search by title or description"),
        catalog: str | None = Query(None, description="Filter by catalog slug"),
        instructor_id: uuid.UUID | None = Query(
            None, description="Filter by instructor user id (owner or credited instructor)"
        ),
        instructor_name: str | None = Query(
            None, description="Filter by instructor name (partial match, owner or credited instructor)"
        ),
    ) -> None:
        self.category = category
        self.level = level
        self.is_free = is_free
        self.search = search
        self.catalog = catalog
        self.instructor_id = instructor_id
        self.instructor_name = instructor_name


class CourseManageFilterParams(CourseFilterParams):
    """Manage listing filters - instructors only ever see their own courses
    (enforced in the service), admins see everything."""

    def __init__(
        self,
        category: CourseCategoryEnum | None = Query(None, description="Filter by category"),
        level: CourseLevelEnum | None = Query(None, description="Filter by level"),
        is_free: bool | None = Query(None, description="Filter by free/paid"),
        search: str | None = Query(None, description="Search by title or description"),
        is_published: bool | None = Query(None, description="Filter by published state"),
        instructor_id: uuid.UUID | None = Query(
            None, description="Filter by instructor user id (owner or credited instructor)"
        ),
        instructor_name: str | None = Query(
            None, description="Filter by instructor name (partial match, owner or credited instructor)"
        ),
    ) -> None:
        super().__init__(
            category=category,
            level=level,
            is_free=is_free,
            search=search,
            instructor_id=instructor_id,
            instructor_name=instructor_name,
        )
        self.is_published = is_published


class CourseThumbnailUploadRequest(CreateDTO):
    file_name: str
    content_type: str
    activate: bool = Field(
        default=True,
        description="False: only return the upload link. Save the returned thumbnail_url on the course "
        "once the upload has finished, so a failed upload never replaces a working image.",
    )


class CourseThumbnailUploadResponse(CreateDTO):
    upload_url: str
    thumbnail_url: str

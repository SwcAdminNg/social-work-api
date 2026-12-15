import enum
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, Numeric, String, Text, or_
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.common.base_entity import BaseEntity
from app.modules.governance.enums import CourseLifecycleEnum


class CourseLevelEnum(str, enum.Enum):
    BEGINNER = "BEGINNER"
    INTERMEDIATE = "INTERMEDIATE"
    ADVANCED = "ADVANCED"


class CourseCategoryEnum(str, enum.Enum):
    DEVELOPMENT = "DEVELOPMENT"
    BUSINESS = "BUSINESS"
    FINANCE_ACCOUNTING = "FINANCE_ACCOUNTING"
    IT_SOFTWARE = "IT_SOFTWARE"
    OFFICE_PRODUCTIVITY = "OFFICE_PRODUCTIVITY"
    PERSONAL_DEVELOPMENT = "PERSONAL_DEVELOPMENT"
    DESIGN = "DESIGN"
    MARKETING = "MARKETING"
    HEALTH_FITNESS = "HEALTH_FITNESS"
    MUSIC = "MUSIC"
    TEACHING_ACADEMICS = "TEACHING_ACADEMICS"
    PHOTOGRAPHY_VIDEO = "PHOTOGRAPHY_VIDEO"
    LIFESTYLE = "LIFESTYLE"
    LANGUAGE = "LANGUAGE"


class CourseItemTypeEnum(str, enum.Enum):
    ASSESSMENT = "ASSESSMENT"
    DOCUMENT = "DOCUMENT"
    VIDEO = "VIDEO"
    LINKS = "LINKS"
    LIVE_SESSION = "LIVE_SESSION"
    # An uploaded interactive HTML package (SCORM 1.2 / 2004, or any zipped
    # web content with an index.html) played inside the learning page.
    SCORM = "SCORM"


class CourseAccessModeEnum(str, enum.Enum):
    SELF_PACED = "SELF_PACED"
    SCHEDULED = "SCHEDULED"


class Course(BaseEntity):
    __tablename__ = "courses"

    title: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(280), unique=True, nullable=False, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    prerequisite: Mapped[str | None] = mapped_column(Text, nullable=True)
    level: Mapped[CourseLevelEnum] = mapped_column(
        Enum(CourseLevelEnum, name="course_level_enum", native_enum=True), nullable=False
    )
    what_you_will_learn: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    category: Mapped[CourseCategoryEnum] = mapped_column(
        Enum(CourseCategoryEnum, name="course_category_enum", native_enum=True), nullable=False
    )
    material_includes: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    requirements: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    is_free: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    price: Mapped[float | None] = mapped_column(Numeric(10, 2), nullable=True)
    thumbnail_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    instructor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True
    )
    is_published: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Announces a course that isn't finished: it is listed publicly with a
    # "Coming Soon" label (even while unpublished) but nobody can enrol in it, buy
    # it or see its lessons. Learners who already have the course keep it.
    is_coming_soon: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, server_default="false")
    is_exclusive: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, server_default="false")
    is_featured: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, server_default="false")
    featured_order: Mapped[int | None] = mapped_column(Integer, nullable=True)
    average_rating: Mapped[float] = mapped_column(Numeric(3, 2), default=0.0, server_default="0.0")
    total_reviews: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    access_mode: Mapped[CourseAccessModeEnum] = mapped_column(
        Enum(CourseAccessModeEnum, name="course_access_mode_enum", native_enum=True),
        nullable=False,
        default=CourseAccessModeEnum.SELF_PACED,
        server_default=CourseAccessModeEnum.SELF_PACED.value,
    )
    access_start_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    access_end_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Bumped whenever a new curriculum item is added (see CourseContentService.create_item)
    # - lets enrolled-course listings flag "new material since you were last here" by
    # comparing this against the student's UserCourseProgress.last_accessed_at.
    content_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Off by default - a course with continuous/ongoing content updates shouldn't
    # let students earn a certificate for a moving target. Instructors opt in
    # explicitly once the course is a fixed, completable body of content.
    certificate_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    # A student must reach this overall score (the average of their best score on
    # every assessment in the course) to earn the certificate - completing every
    # item isn't enough on its own. See CertificateService.evaluate_course_result.
    certificate_pass_mark_percentage: Mapped[int] = mapped_column(
        Integer, nullable=False, default=70, server_default="70"
    )
    # Null falls back to the first active global (owner_id=None) CertificateTemplate
    # - see CertificateService._resolve_template - so a course "just works" the
    # moment at least one global template has been seeded/created.
    certificate_template_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("certificate_templates.id", ondelete="SET NULL"), nullable=True
    )
    # Governance lifecycle of the live course (see app/modules/governance).
    # `is_published` is kept in sync (True only when PUBLISHED) so every existing
    # learner-facing filter keeps working unchanged.
    governance_status: Mapped[CourseLifecycleEnum] = mapped_column(
        Enum(CourseLifecycleEnum, name="course_lifecycle_enum", native_enum=True),
        nullable=False,
        default=CourseLifecycleEnum.DRAFT,
        server_default=CourseLifecycleEnum.DRAFT.value,
    )
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    current_version_label: Mapped[str | None] = mapped_column(String(20), nullable=True)

    @property
    def is_open_for_enrolment(self) -> bool:
        return bool(self.is_published and not self.is_coming_soon)

    @classmethod
    def publicly_listed(cls):
        """SQL condition for courses shown in the public catalogue."""
        return or_(cls.is_published.is_(True), cls.is_coming_soon.is_(True))


class CourseCatalog(BaseEntity):
    __tablename__ = "course_catalogs"

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(280), unique=True, nullable=False, index=True)
    categories: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    icon_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)


class CourseSection(BaseEntity):
    __tablename__ = "course_sections"

    course_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("courses.id"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    order_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Draft layer (see governance DraftService). NULL = a live row learners see;
    # set = part of that revision's hidden working copy of a published course.
    revision_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("course_revisions.id"), nullable=True, index=True
    )
    # The live row this draft row shadows; NULL on a draft row means "newly added".
    draft_of_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("course_sections.id"), nullable=True, index=True
    )


class CourseItem(BaseEntity):
    __tablename__ = "course_items"

    section_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("course_sections.id"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    item_type: Mapped[CourseItemTypeEnum] = mapped_column(
        Enum(CourseItemTypeEnum, name="course_item_type_enum", native_enum=True), nullable=False
    )
    order_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_preview: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    estimated_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Learner-facing lesson text shown above the item's activity (video, quiz, ...).
    # Plain text: blank line = new paragraph, "- " = bullet, "## " = sub-heading,
    # "**bold**" = emphasis. Deliberately not named `description` - the create/update
    # payloads already use that for a LINKS item's own link description.
    item_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Draft layer - same meaning as on CourseSection.
    revision_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("course_revisions.id"), nullable=True, index=True
    )
    draft_of_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("course_items.id"), nullable=True, index=True
    )


# -- draft layer visibility ------------------------------------------------------
#
# Rows of a revision's hidden working copy (revision_id set) must never reach a
# learner. Rather than trusting every query to remember a filter, every ORM
# SELECT in every session gets `revision_id IS NULL` on CourseSection and
# CourseItem automatically - including joins, counts and subqueries. Governance
# and manage code that genuinely needs draft rows opts in for a block of work
# with `include_drafts(session)` (see app/modules/governance/draft_scope.py) or
# per statement with `.execution_options(include_drafts=True)`.

from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session, with_loader_criteria  # noqa: E402


@event.listens_for(Session, "do_orm_execute")
def _hide_draft_layer(state) -> None:
    if (
        not state.is_select
        or state.is_column_load  # refresh() of an already-loaded object
        or state.is_relationship_load
        or state.execution_options.get("include_drafts", False)
        or state.session.info.get("include_drafts", False)
    ):
        return
    state.statement = state.statement.options(
        with_loader_criteria(CourseSection, lambda cls: cls.revision_id.is_(None), include_aliases=True),
        with_loader_criteria(CourseItem, lambda cls: cls.revision_id.is_(None), include_aliases=True),
    )

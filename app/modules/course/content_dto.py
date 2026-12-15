import uuid
from datetime import datetime
from enum import Enum

from pydantic import EmailStr, Field

from app.common.base_dto import AuditDTO, BaseDTO, CreateDTO, UpdateDTO
from app.modules.course.content_entity import (
    AssessmentTypeEnum,
    EssaySubmissionModeEnum,
    LiveSessionStatusEnum,
    MultiAnswerModeEnum,
    VideoStatusEnum,
)
from app.modules.course.dto import CourseInstructorReadDTO, CourseReadDTO, PublicCourseReadDTO
from app.modules.course.entity import CourseItemTypeEnum
from app.modules.marking.entity import LearnerResultStatusEnum, MarkRecommendationEnum

# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


class CourseSectionCreateDTO(CreateDTO):
    title: str = Field(min_length=1, max_length=255)
    order_index: int = 0
    # Names of guest lecturer(s) covering this section, if any. Each name is
    # automatically credited on the course's instructor list, flagged as a guest.
    # Leave unset/empty for a section taught by the course's regular instructor(s).
    guest_instructors: list[str] | None = None


class CourseSectionUpdateDTO(UpdateDTO):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    order_index: int | None = None
    # Replaces the full set of guest lecturers for this section when provided.
    guest_instructors: list[str] | None = None


class SectionOrderEntryDTO(BaseDTO):
    id: uuid.UUID
    order_index: int


class CourseSectionReorderDTO(BaseDTO):
    sections: list[SectionOrderEntryDTO]


# ---------------------------------------------------------------------------
# Assessment settings - shared by item creation and the settings-patch endpoint
# ---------------------------------------------------------------------------


class CourseQuizSettingsInDTO(CreateDTO):
    max_attempts: int | None = Field(default=None, ge=1)
    pass_mark_percentage: int = Field(default=70, ge=0, le=100)
    show_result_to_student: bool = True


class CourseQuizSettingsPatchDTO(UpdateDTO):
    max_attempts: int | None = Field(default=None, ge=1)
    pass_mark_percentage: int | None = Field(default=None, ge=0, le=100)
    show_result_to_student: bool | None = None


class CourseEssaySettingsInDTO(CreateDTO):
    question: str = Field(min_length=1)
    description: str = Field(min_length=1)
    submission_mode: EssaySubmissionModeEnum
    # Only meaningfully enforced when this essay is a final assessment (see
    # `is_final_assessment` on CourseItemCreateDTO) - a regular essay has no
    # pass/fail concept and unlimited resubmission regardless of these.
    pass_mark_percentage: int = Field(default=70, ge=0, le=100)
    max_attempts: int | None = Field(default=None, ge=1)
    requires_moderation: bool | None = Field(
        default=None,
        description="Route marks through moderation and approval before learners see them. "
        "Defaults to on for final assessments. Applies while content governance is enabled.",
    )


class CourseEssaySettingsPatchDTO(UpdateDTO):
    question: str | None = Field(default=None, min_length=1)
    description: str | None = Field(default=None, min_length=1)
    submission_mode: EssaySubmissionModeEnum | None = None
    pass_mark_percentage: int | None = Field(default=None, ge=0, le=100)
    max_attempts: int | None = Field(default=None, ge=1)
    requires_moderation: bool | None = None


class CourseQuizGroupSettingsInDTO(CreateDTO):
    max_attempts: int | None = Field(default=None, ge=1)
    pass_mark_percentage: int = Field(default=70, ge=0, le=100)
    show_result_to_student: bool = True
    # Null = untimed.
    time_limit_seconds: int | None = Field(default=None, ge=30)


class CourseQuizGroupSettingsPatchDTO(UpdateDTO):
    max_attempts: int | None = Field(default=None, ge=1)
    pass_mark_percentage: int | None = Field(default=None, ge=0, le=100)
    show_result_to_student: bool | None = None
    time_limit_seconds: int | None = Field(default=None, ge=30)


# ---------------------------------------------------------------------------
# Items - create/update payloads
# ---------------------------------------------------------------------------


class CourseItemCreateDTO(CreateDTO):
    title: str = Field(min_length=1, max_length=255)
    item_type: CourseItemTypeEnum
    order_index: int = 0
    is_preview: bool = False
    # Optional estimate of how long a learner takes to get through this item.
    estimated_minutes: int | None = Field(default=None, ge=0)
    # Optional lesson text shown to learners above the item's activity. Any item type.
    item_description: str | None = Field(default=None, max_length=10000)
    # Required only when item_type == DOCUMENT, used to build the R2 storage key.
    file_name: str | None = Field(default=None, max_length=255)
    # Only meaningful when item_type == DOCUMENT. Off by default so a newly
    # uploaded document is view/stream-only until the instructor opts it in.
    downloadable: bool = False
    # SCORM only (file_name above is the zip's name). When false, simply opening
    # the package completes the item - for content that never reports status.
    scorm_completion_from_package: bool = True
    # Required only when item_type == LINKS.
    url: str | None = Field(default=None, max_length=2000)
    label: str | None = Field(default=None, max_length=255)
    description: str | None = None
    # Required only when item_type == ASSESSMENT.
    assessment_type: AssessmentTypeEnum | None = None
    due_date: datetime | None = None
    quiz_settings: CourseQuizSettingsInDTO | None = None
    essay_settings: CourseEssaySettingsInDTO | None = None
    # Required only when assessment_type == QUIZ_GROUP. Sections (the nested
    # quizzes) and their question pools are added afterward via their own
    # endpoints, same as standalone quiz questions.
    quiz_group_settings: CourseQuizGroupSettingsInDTO | None = None
    # Marks this assessment as the section's gate: a student must pass it to
    # unlock the next section, and exhausting its retries without passing resets
    # the section (or the whole course, if this is the course's last section) -
    # see the instructor-facing docs for the full flow. At most one per section.
    # If true and the type's own `max_attempts` is left unset, it defaults to 1
    # instead of unlimited - a final assessment needs *some* retry cap for the
    # reset to ever trigger.
    is_final_assessment: bool = False
    # Required only when item_type == LIVE_SESSION.
    scheduled_start_at: datetime | None = None
    duration_minutes: int | None = Field(default=None, ge=5, le=600)
    # Optional named guest/lecturer, only meaningful for LIVE_SESSION items.
    guest_name: str | None = Field(default=None, max_length=255)
    guest_title: str | None = Field(default=None, max_length=255)


class CourseAssessmentUpdateDTO(UpdateDTO):
    """Partial update for assessment-level settings. Use `model_dump(exclude_unset=True)`
    so an omitted `due_date` leaves it untouched while an explicit `"due_date": null`
    clears it."""

    due_date: datetime | None = None
    quiz_settings: CourseQuizSettingsPatchDTO | None = None
    essay_settings: CourseEssaySettingsPatchDTO | None = None
    quiz_group_settings: CourseQuizGroupSettingsPatchDTO | None = None
    is_final_assessment: bool | None = None


class CourseItemUpdateDTO(UpdateDTO):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    order_index: int | None = None
    is_preview: bool | None = None
    estimated_minutes: int | None = Field(default=None, ge=0)
    # Send an empty string or null to clear it.
    item_description: str | None = Field(default=None, max_length=10000)
    # Only settable when the item is a DOCUMENT.
    downloadable: bool | None = None
    # Only settable when the item is SCORM.
    scorm_completion_from_package: bool | None = None
    # Only settable when the item is LINKS.
    url: str | None = Field(default=None, max_length=2000)
    label: str | None = Field(default=None, max_length=255)
    description: str | None = None
    # Only settable when the item is LIVE_SESSION, and only before it has started.
    scheduled_start_at: datetime | None = None
    duration_minutes: int | None = Field(default=None, ge=5, le=600)
    guest_name: str | None = Field(default=None, max_length=255)
    guest_title: str | None = Field(default=None, max_length=255)


class ItemOrderEntryDTO(BaseDTO):
    id: uuid.UUID
    order_index: int


class CourseItemReorderDTO(BaseDTO):
    items: list[ItemOrderEntryDTO]


# ---------------------------------------------------------------------------
# Video
# ---------------------------------------------------------------------------


class CourseVideoPublicDTO(BaseDTO):
    status: VideoStatusEnum
    playback_url: str | None = None
    thumbnail_url: str | None = None
    duration_seconds: int | None = None


class CourseVideoManageDTO(CourseVideoPublicDTO):
    bunny_video_guid: str


class VideoUploadCredentialsDTO(BaseDTO):
    """Everything the frontend needs to start a resumable (TUS) upload directly
    to Bunny Stream - no file bytes ever touch our API."""

    tus_endpoint: str
    library_id: str
    video_id: str
    authorization_signature: str
    authorization_expire: int


# ---------------------------------------------------------------------------
# Document
# ---------------------------------------------------------------------------


class CourseDocumentPublicDTO(BaseDTO):
    file_name: str
    mime_type: str | None = None
    file_size_bytes: int | None = None
    is_uploaded: bool
    downloadable: bool


class CourseDocumentManageDTO(CourseDocumentPublicDTO):
    storage_key: str


class RevisionDocumentUrlDTO(BaseDTO):
    download_url: str
    view_url: str
    file_name: str
    mime_type: str | None = None
    file_size_bytes: int | None = None


class DocumentUploadCredentialsDTO(BaseDTO):
    upload_url: str
    storage_key: str


class DocumentFinalizeDTO(BaseDTO):
    mime_type: str | None = None
    file_size_bytes: int | None = Field(default=None, ge=0)


# ---------------------------------------------------------------------------
# SCORM / interactive package
# ---------------------------------------------------------------------------


class CourseScormPackagePublicDTO(BaseDTO):
    status: VideoStatusEnum
    scorm_version: str | None = None
    manifest_title: str | None = None
    completion_from_package: bool = True


class CourseScormPackageManageDTO(CourseScormPackagePublicDTO):
    file_name: str
    file_size_bytes: int | None = None
    storage_key: str
    launch_path: str | None = None
    manifest_identifier: str | None = None
    file_count: int | None = None
    total_size_bytes: int | None = None
    error_message: str | None = None


class ScormUploadCredentialsDTO(BaseDTO):
    upload_url: str
    storage_key: str


class ScormFinalizeDTO(BaseDTO):
    file_size_bytes: int | None = Field(default=None, ge=0)


class PublicItemPreviewDTO(BaseDTO):
    """What a visitor needs to open a free-preview item from the course page.
    Only the fields for the item's own type are set."""

    item_type: CourseItemTypeEnum
    # DOCUMENT: an inline view URL (for an <iframe>) and, if the document is
    # downloadable, a download URL. Both are short-lived signed links.
    view_url: str | None = None
    download_url: str | None = None
    file_name: str | None = None
    mime_type: str | None = None
    # SCORM: a preview-mode launch - the package runs, nothing is saved.
    launch_url: str | None = None
    scorm_version: str | None = None
    expires_at: datetime | None = None


class ScormLaunchDTO(BaseDTO):
    """A staff preview launch: nothing the package reports is saved."""

    launch_url: str
    launch_path: str
    scorm_version: str | None = None
    expires_at: datetime


# ---------------------------------------------------------------------------
# Links
# ---------------------------------------------------------------------------


class CourseLinkDTO(BaseDTO):
    url: str
    label: str | None = None
    description: str | None = None


# ---------------------------------------------------------------------------
# Live session
# ---------------------------------------------------------------------------


class CourseLiveSessionDTO(BaseDTO):
    scheduled_start_at: datetime
    duration_minutes: int
    guest_name: str | None = None
    guest_title: str | None = None
    status: LiveSessionStatusEnum
    # Only tells you a recording exists - fetching an actual playable URL requires
    # a fresh signed link per request (daily.co doesn't offer a permanent one), so
    # that's only exposed via GET /learning/courses/{course_id}/items/{item_id},
    # not on this bulk curriculum-tree view. Same convention as CourseDocument's
    # download URL, which also isn't included here.
    recording_status: VideoStatusEnum | None = None


class LiveSessionJoinDTO(BaseDTO):
    # Full daily.co URL (room + auth token baked in via ?t=...) - the frontend just
    # redirects/opens this; the call itself runs entirely on daily.co's own hosted
    # page (their subdomain, e.g. socialworknigeria.daily.co), not embedded in-app.
    join_url: str
    is_owner: bool
    expires_at: datetime


class LiveSessionExternalInviteCreateDTO(CreateDTO):
    email: EmailStr
    name: str | None = Field(default=None, max_length=255)


class LiveSessionExternalInviteBulkCreateDTO(CreateDTO):
    invites: list[LiveSessionExternalInviteCreateDTO] = Field(min_length=1, max_length=100)


class LiveSessionExternalInviteReadDTO(AuditDTO):
    live_session_id: uuid.UUID
    email: str
    name: str | None = None
    invited_by_id: uuid.UUID | None = None
    expires_at: datetime
    revoked_at: datetime | None = None
    last_joined_at: datetime | None = None
    join_count: int


class LiveSessionExternalJoinDTO(BaseDTO):
    # Same shape as LiveSessionJoinDTO, kept separate since a guest is never an
    # owner and this is reached via a one-off token rather than a logged-in user.
    join_url: str
    expires_at: datetime


# ---------------------------------------------------------------------------
# Quiz
# ---------------------------------------------------------------------------


class QuizOptionCreateDTO(CreateDTO):
    text: str = Field(min_length=1, max_length=500)
    is_correct: bool = False
    order_index: int = 0


class QuizOptionUpdateDTO(UpdateDTO):
    text: str | None = Field(default=None, min_length=1, max_length=500)
    is_correct: bool | None = None
    order_index: int | None = None


class QuizQuestionCreateDTO(CreateDTO):
    text: str = Field(min_length=1)
    order_index: int = 0
    allow_multiple_answers: bool = False
    # Only meaningful when allow_multiple_answers is True; defaults to OR (partial
    # credit for each correctly ticked option) when left unset. Must be omitted/None
    # for single-answer questions.
    multi_answer_mode: MultiAnswerModeEnum | None = None
    options: list[QuizOptionCreateDTO] = Field(default_factory=list)


class QuizQuestionUpdateDTO(UpdateDTO):
    text: str | None = Field(default=None, min_length=1)
    order_index: int | None = None
    allow_multiple_answers: bool | None = None
    multi_answer_mode: MultiAnswerModeEnum | None = None


class AssessmentAIProviderEnum(str, Enum):
    GEMINI = "GEMINI"
    OPENAI = "OPENAI"
    DEEPSEEK = "DEEPSEEK"


class QuizAIGenerateRequestDTO(CreateDTO):
    prompt: str = Field(min_length=1, max_length=5000)
    question_count: int = Field(default=10, ge=1, le=50)
    options_per_question: int = Field(default=4, ge=2, le=6)
    persist: bool = True
    provider: AssessmentAIProviderEnum = AssessmentAIProviderEnum.DEEPSEEK
    model: str | None = Field(default=None, min_length=1, max_length=100)


class CourseQuizOptionPublicDTO(BaseDTO):
    id: uuid.UUID
    text: str
    order_index: int


class CourseQuizOptionManageDTO(CourseQuizOptionPublicDTO):
    is_correct: bool


class CourseQuizQuestionPublicDTO(BaseDTO):
    id: uuid.UUID
    text: str
    order_index: int
    allow_multiple_answers: bool
    multi_answer_mode: MultiAnswerModeEnum | None
    options: list[CourseQuizOptionPublicDTO]


class CourseQuizQuestionManageDTO(BaseDTO):
    id: uuid.UUID
    text: str
    order_index: int
    allow_multiple_answers: bool
    multi_answer_mode: MultiAnswerModeEnum | None
    options: list[CourseQuizOptionManageDTO]


class QuizAIAutocompleteResponseDTO(BaseDTO):
    source_file_name: str
    source_mime_type: str | None = None
    extracted_text_preview: str
    provider: AssessmentAIProviderEnum
    model: str
    persisted: bool
    generated_questions: list[QuizQuestionCreateDTO]
    created_questions: list[CourseQuizQuestionManageDTO] = Field(default_factory=list)


class QuizAIGenerateResponseDTO(BaseDTO):
    prompt: str
    provider: AssessmentAIProviderEnum
    model: str
    persisted: bool
    generated_questions: list[QuizQuestionCreateDTO]
    created_questions: list[CourseQuizQuestionManageDTO] = Field(default_factory=list)


class CourseQuizDetailDTO(BaseDTO):
    max_attempts: int | None
    pass_mark_percentage: int
    show_result_to_student: bool
    questions: list[CourseQuizQuestionPublicDTO]


class CourseQuizManageDetailDTO(BaseDTO):
    max_attempts: int | None
    pass_mark_percentage: int
    show_result_to_student: bool
    questions: list[CourseQuizQuestionManageDTO]


class CourseEssayDetailDTO(BaseDTO):
    question: str
    description: str
    submission_mode: EssaySubmissionModeEnum
    pass_mark_percentage: int
    max_attempts: int | None
    requires_moderation: bool = False


# ---------------------------------------------------------------------------
# Quiz group (nested quizzes) - instructor/admin authoring side
# ---------------------------------------------------------------------------


class QuizGroupSectionCreateDTO(CreateDTO):
    title: str = Field(min_length=1, max_length=255)
    order_index: int = 0
    # How many questions to randomly draw from this section's pool per attempt.
    # Null/omitted = ask every question in the pool every time.
    questions_to_ask: int | None = Field(default=None, ge=1)


class QuizGroupSectionUpdateDTO(UpdateDTO):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    order_index: int | None = None
    questions_to_ask: int | None = Field(default=None, ge=1)


class CourseQuizGroupSectionManageDTO(BaseDTO):
    id: uuid.UUID
    title: str
    order_index: int
    questions_to_ask: int | None
    questions: list[CourseQuizQuestionManageDTO]


class CourseQuizGroupSectionPublicDTO(BaseDTO):
    """Public view deliberately omits the question pool - questions are only
    revealed once a student starts an attempt, so a fixed set can't be studied
    ahead of time and repeat attempts can draw a different subset."""

    id: uuid.UUID
    title: str
    order_index: int
    question_count: int  # how many questions this section will actually ask


class CourseQuizGroupManageDetailDTO(BaseDTO):
    max_attempts: int | None
    pass_mark_percentage: int
    show_result_to_student: bool
    time_limit_seconds: int | None
    sections: list[CourseQuizGroupSectionManageDTO]


class CourseQuizGroupDetailDTO(BaseDTO):
    max_attempts: int | None
    pass_mark_percentage: int
    show_result_to_student: bool
    time_limit_seconds: int | None
    sections: list[CourseQuizGroupSectionPublicDTO]


# ---------------------------------------------------------------------------
# Assessment - the item-level wrapper around quiz/essay/quiz-group settings
# ---------------------------------------------------------------------------


class CourseAssessmentPublicDTO(BaseDTO):
    id: uuid.UUID
    assessment_type: AssessmentTypeEnum
    due_date: datetime | None
    is_final_assessment: bool
    quiz: CourseQuizDetailDTO | None = None
    essay: CourseEssayDetailDTO | None = None
    quiz_group: CourseQuizGroupDetailDTO | None = None


class CourseAssessmentManageDTO(BaseDTO):
    id: uuid.UUID
    assessment_type: AssessmentTypeEnum
    due_date: datetime | None
    is_final_assessment: bool
    quiz: CourseQuizManageDetailDTO | None = None
    essay: CourseEssayDetailDTO | None = None
    quiz_group: CourseQuizGroupManageDetailDTO | None = None


# ---------------------------------------------------------------------------
# Items - read tiers (assembled by the service, not built via from_attributes,
# since video/document/quiz live in separate tables with no ORM relationship)
# ---------------------------------------------------------------------------


class CourseItemReadDTO(AuditDTO):
    section_id: uuid.UUID
    title: str
    item_type: CourseItemTypeEnum
    order_index: int
    is_preview: bool
    estimated_minutes: int | None = None
    item_description: str | None = None
    video: CourseVideoPublicDTO | None = None
    document: CourseDocumentPublicDTO | None = None
    assessment: CourseAssessmentPublicDTO | None = None
    link: CourseLinkDTO | None = None
    live_session: CourseLiveSessionDTO | None = None
    scorm: CourseScormPackagePublicDTO | None = None


class CourseItemManageReadDTO(AuditDTO):
    section_id: uuid.UUID
    title: str
    item_type: CourseItemTypeEnum
    order_index: int
    is_preview: bool
    estimated_minutes: int | None = None
    item_description: str | None = None
    video: CourseVideoManageDTO | None = None
    document: CourseDocumentManageDTO | None = None
    assessment: CourseAssessmentManageDTO | None = None
    link: CourseLinkDTO | None = None
    live_session: CourseLiveSessionDTO | None = None
    scorm: CourseScormPackageManageDTO | None = None


class CourseSectionReadDTO(AuditDTO):
    course_id: uuid.UUID
    title: str
    order_index: int
    items: list[CourseItemReadDTO] = Field(default_factory=list)
    guest_instructors: list[CourseInstructorReadDTO] = Field(default_factory=list)


class CourseSectionManageReadDTO(AuditDTO):
    course_id: uuid.UUID
    title: str
    order_index: int
    items: list[CourseItemManageReadDTO] = Field(default_factory=list)
    guest_instructors: list[CourseInstructorReadDTO] = Field(default_factory=list)


class CourseDetailDTO(CourseReadDTO):
    sections: list[CourseSectionReadDTO] = Field(default_factory=list)


from app.modules.course.dto import CourseReadDTO, PublicCourseReadDTO
from app.modules.governance.dto import CourseGovernanceDTO


class CourseManageDetailDTO(CourseReadDTO):
    sections: list[CourseSectionManageReadDTO] = Field(default_factory=list)
    # Which content `sections` shows (live, or the open working copy) and the
    # course's governance state. Absent when governance data isn't requested.
    governance: CourseGovernanceDTO | None = None

class PublicCourseDetailDTO(PublicCourseReadDTO):
    sections: list[CourseSectionReadDTO] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Essay grading (instructor/admin side)
# ---------------------------------------------------------------------------


class EssaySubmissionListItemDTO(BaseDTO):
    user_id: uuid.UUID
    user_full_name: str
    user_email: str
    content_text: str | None
    document_file_name: str | None
    document_download_url: str | None
    submitted_at: datetime
    score: float | None
    is_published: bool
    feedback: str | None
    # Marking workflow state of the current attempt (see app/modules/marking).
    result_status: LearnerResultStatusEnum | None = None
    current_mark_id: uuid.UUID | None = None
    # The in-progress mark's working score (marker's, or the moderator's amendment).
    working_score: float | None = None


class EssayGradeDTO(CreateDTO):
    score: float = Field(ge=0, le=100)
    feedback: str | None = None
    is_published: bool = Field(
        default=False,
        description="Only honoured when the essay doesn't require moderation; otherwise results are "
        "published after moderation and approval.",
    )
    recommendation: MarkRecommendationEnum | None = Field(default=None, description="Marker's pass/fail recommendation")
    submit_for_moderation: bool = Field(
        default=False, description="Moderated essays: send this draft mark straight to the moderator"
    )

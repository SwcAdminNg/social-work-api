import json
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.api_route import NoNullAPIRoute
from app.common.pagination import PaginatedResponse, PaginationParams
from app.common.responses import ApiResponse
from app.core.database import get_db
from app.core.qstash import verify_qstash_signature
from app.modules.auth.dependencies import get_current_user, get_current_user_optional, get_current_admin_user
from app.modules.governance.dependencies import get_current_content_staff
from app.modules.course.content_dto import (
    AssessmentAIProviderEnum,
    CourseAssessmentUpdateDTO,
    CourseDetailDTO,
    CourseItemCreateDTO,
    CourseItemManageReadDTO,
    CourseItemReorderDTO,
    CourseItemUpdateDTO,
    CourseManageDetailDTO,
    CourseQuizGroupSectionManageDTO,
    CourseQuizOptionManageDTO,
    CourseQuizQuestionManageDTO,
    CourseSectionCreateDTO,
    CourseSectionManageReadDTO,
    CourseSectionReorderDTO,
    CourseSectionUpdateDTO,
    DocumentFinalizeDTO,
    DocumentUploadCredentialsDTO,
    EssayGradeDTO,
    EssaySubmissionListItemDTO,
    LiveSessionExternalInviteBulkCreateDTO,
    LiveSessionExternalInviteReadDTO,
    LiveSessionExternalJoinDTO,
    LiveSessionJoinDTO,
    QuizAIGenerateRequestDTO,
    QuizAIGenerateResponseDTO,
    QuizAIAutocompleteResponseDTO,
    ScormFinalizeDTO,
    PublicItemPreviewDTO,
    ScormLaunchDTO,
    ScormUploadCredentialsDTO,
    QuizGroupSectionCreateDTO,
    QuizGroupSectionUpdateDTO,
    QuizOptionCreateDTO,
    QuizOptionUpdateDTO,
    QuizQuestionCreateDTO,
    QuizQuestionUpdateDTO,
    VideoUploadCredentialsDTO,
    PublicCourseDetailDTO,
)
from app.modules.course.content_service import CourseContentService
from app.modules.learning.dto import QuizAttemptReviewDTO
from app.modules.course.live_session_service import LiveSessionService
from app.modules.course.dto import (
    CourseCreateDTO,
    CourseFilterParams,
    CourseManageFilterParams,
    CourseReadDTO,
    CourseThumbnailUploadRequest,
    CourseThumbnailUploadResponse,
    CourseUpdateDTO,
    EnrolledCourseFilterParams,
    PublicCourseReadDTO,
    SetFeaturedCoursesDTO,
    CourseCatalogCreateDTO,
    CourseCatalogReadDTO,
    CourseCatalogUpdateDTO,
    PublicCourseCatalogReadDTO,
)
from app.modules.course.service import CourseService, CourseCatalogService
from app.modules.user.entity import User

router = APIRouter(prefix="/courses", tags=["Courses"], route_class=NoNullAPIRoute)


# ---------------------------------------------------------------------------
# Course CRUD
# ---------------------------------------------------------------------------


@router.post(
    "",
    response_model=ApiResponse[CourseReadDTO],
    status_code=status.HTTP_201_CREATED,
    summary="Create a draft course (admin or instructor)",
)
async def create_course(
    payload: CourseCreateDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CourseReadDTO]:
    service = CourseService(db)
    course = await service.create(payload, current_user)
    data = CourseReadDTO.model_validate(course)
    await service.attach_instructors([data])
    await service.attach_estimated_time([data])
    return ApiResponse(message="Course created successfully", data=data)


@router.post(
    "/manage/{course_id}/thumbnail-upload-url",
    response_model=ApiResponse[CourseThumbnailUploadResponse],
    summary="Get a pre-signed URL to upload a course thumbnail (admin or owning instructor)",
)
async def get_thumbnail_upload_url(
    course_id: uuid.UUID,
    payload: CourseThumbnailUploadRequest,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CourseThumbnailUploadResponse]:
    data = await CourseService(db).generate_thumbnail_upload_url(course_id, payload, current_user)
    return ApiResponse(message="Thumbnail upload URL generated successfully", data=data)


@router.get(
    "",
    response_model=PaginatedResponse[PublicCourseReadDTO],
    summary="List published courses (public)",
)
async def list_courses(
    pagination: PaginationParams = Depends(),
    filters: CourseFilterParams = Depends(),
    current_user: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[PublicCourseReadDTO]:
    service = CourseService(db)
    items, total = await service.list_published(pagination, filters)
    
    data = PaginatedResponse.create(
        items=[PublicCourseReadDTO.model_validate(c, from_attributes=True) for c in items],
        total_items=total,
        params=pagination,
    )

    await service.attach_instructors(data.data)
    await service.attach_estimated_time(data.data)

    if current_user:
        enrolled_ids, access_ids = await service.get_course_access_details(current_user, [c.id for c in items])
        bookmark_ids = await service.get_bookmark_ids(current_user, [c.id for c in items])
        for item in data.data:
            item.is_enrolled = item.id in enrolled_ids
            item.has_access = item.id in access_ids
            item.is_bookmarked = item.id in bookmark_ids
        await service.attach_progress_status(data.data, current_user)

    return data

@router.put(
    "/featured",
    response_model=ApiResponse[None],
    summary="Set featured courses (admin only)",
)
async def set_featured_courses(
    payload: SetFeaturedCoursesDTO,
    current_admin: User = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseService(db).set_featured_courses(payload.course_ids, current_admin)
    return ApiResponse(message="Featured courses updated successfully")

@router.get(
    "/featured",
    response_model=PaginatedResponse[PublicCourseReadDTO],
    summary="List featured courses (public)",
)
async def list_featured_courses(
    pagination: PaginationParams = Depends(),
    current_user: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[PublicCourseReadDTO]:
    service = CourseService(db)
    items, total = await service.list_featured_courses(pagination)
    
    data = PaginatedResponse.create(
        items=[PublicCourseReadDTO.model_validate(c, from_attributes=True) for c in items],
        total_items=total,
        params=pagination,
    )

    await service.attach_instructors(data.data)
    await service.attach_estimated_time(data.data)

    if current_user:
        enrolled_ids, access_ids = await service.get_course_access_details(current_user, [c.id for c in items])
        bookmark_ids = await service.get_bookmark_ids(current_user, [c.id for c in items])
        for item in data.data:
            item.is_enrolled = item.id in enrolled_ids
            item.has_access = item.id in access_ids
            item.is_bookmarked = item.id in bookmark_ids
        await service.attach_progress_status(data.data, current_user)

    return data


@router.get(
    "/recent",
    response_model=PaginatedResponse[PublicCourseReadDTO],
    summary="List recently added courses (public)",
)
async def list_recent_courses(
    pagination: PaginationParams = Depends(),
    current_user: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[PublicCourseReadDTO]:
    service = CourseService(db)
    items, total = await service.list_recent_courses(pagination)

    data = PaginatedResponse.create(
        items=[PublicCourseReadDTO.model_validate(c, from_attributes=True) for c in items],
        total_items=total,
        params=pagination,
    )

    await service.attach_instructors(data.data)
    await service.attach_estimated_time(data.data)

    if current_user:
        enrolled_ids, access_ids = await service.get_course_access_details(current_user, [c.id for c in items])
        bookmark_ids = await service.get_bookmark_ids(current_user, [c.id for c in items])
        for item in data.data:
            item.is_enrolled = item.id in enrolled_ids
            item.has_access = item.id in access_ids
            item.is_bookmarked = item.id in bookmark_ids
        await service.attach_progress_status(data.data, current_user)

    return data

@router.post(
    "/catalogs",
    response_model=ApiResponse[CourseCatalogReadDTO],
    status_code=status.HTTP_201_CREATED,
    summary="Create a new course catalog (admin only)",
)
async def create_course_catalog(
    payload: CourseCatalogCreateDTO,
    current_admin: User = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CourseCatalogReadDTO]:
    catalog = await CourseCatalogService(db).create(payload)
    return ApiResponse(
        message="Course catalog created successfully",
        data=CourseCatalogReadDTO.model_validate(catalog)
    )

@router.patch(
    "/catalogs/{catalog_id}",
    response_model=ApiResponse[CourseCatalogReadDTO],
    summary="Edit a course catalog's name, description, icon or mapped categories (admin only)",
)
async def update_course_catalog(
    catalog_id: uuid.UUID,
    payload: CourseCatalogUpdateDTO,
    current_admin: User = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CourseCatalogReadDTO]:
    catalog = await CourseCatalogService(db).update(catalog_id, payload)
    return ApiResponse(
        message="Course catalog updated successfully", data=CourseCatalogReadDTO.model_validate(catalog)
    )


@router.delete(
    "/catalogs/{catalog_id}",
    response_model=ApiResponse[None],
    summary="Delete a course catalog (admin only). Courses are not affected - a catalog only groups categories.",
)
async def delete_course_catalog(
    catalog_id: uuid.UUID,
    current_admin: User = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseCatalogService(db).delete(catalog_id, current_admin.id)
    return ApiResponse(message="Course catalog deleted successfully")


@router.get(
    "/catalogs",
    response_model=ApiResponse[list[PublicCourseCatalogReadDTO]],
    summary="List course catalogs (public)",
)
async def list_course_catalogs(
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[PublicCourseCatalogReadDTO]]:
    catalogs = await CourseCatalogService(db).list_catalogs_public()
    return ApiResponse(
        message="Course catalogs retrieved successfully",
        data=catalogs
    )

@router.get(
    "/enrolled",
    response_model=PaginatedResponse[CourseReadDTO],
    summary="List courses the current user is enrolled in",
)
async def list_enrolled_courses(
    pagination: PaginationParams = Depends(),
    filters: EnrolledCourseFilterParams = Depends(),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[CourseReadDTO]:
    service = CourseService(db)
    items, total = await service.list_enrolled(current_user, pagination, filters.search, filters.status)
    data = PaginatedResponse.create(
        items=[CourseReadDTO.model_validate(item) for item in items], total_items=total, params=pagination
    )
    await service.attach_instructors(data.data)
    await service.attach_estimated_time(data.data)

    bookmark_ids = await service.get_bookmark_ids(current_user, [item.id for item in data.data])
    for item in data.data:
        item.is_bookmarked = item.id in bookmark_ids
        item.is_enrolled = True
    await service.attach_progress_status(data.data, current_user)

    return data


@router.get(
    "/bookmarked",
    response_model=PaginatedResponse[CourseReadDTO],
    summary="List courses the current user has bookmarked",
)
async def list_bookmarked_courses(
    pagination: PaginationParams = Depends(),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[CourseReadDTO]:
    service = CourseService(db)
    items, total = await service.list_bookmarked(current_user, pagination)
    data = PaginatedResponse.create(
        items=[CourseReadDTO.model_validate(item) for item in items], total_items=total, params=pagination
    )
    await service.attach_instructors(data.data)
    await service.attach_estimated_time(data.data)

    enrolled_ids, _ = await service.get_course_access_details(current_user, [item.id for item in data.data])
    for item in data.data:
        item.is_bookmarked = True
        item.is_enrolled = item.id in enrolled_ids
    await service.attach_progress_status(data.data, current_user)

    return data


@router.post(
    "/{course_id}/bookmark",
    response_model=ApiResponse[None],
    summary="Bookmark a course (enrolled or not) for the current user",
)
async def bookmark_course(
    course_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseService(db).add_bookmark(current_user, course_id)
    return ApiResponse(message="Course bookmarked successfully")


@router.delete(
    "/{course_id}/bookmark",
    response_model=ApiResponse[None],
    summary="Remove a bookmark from a course for the current user",
)
async def unbookmark_course(
    course_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseService(db).remove_bookmark(current_user, course_id)
    return ApiResponse(message="Bookmark removed successfully")


@router.get(
    "/manage",
    response_model=PaginatedResponse[CourseReadDTO],
    summary="List manageable courses - own courses for instructors, all for admins",
)
async def list_manage_courses(
    pagination: PaginationParams = Depends(),
    filters: CourseManageFilterParams = Depends(),
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[CourseReadDTO]:
    service = CourseService(db)
    items, total = await service.list_manage(pagination, filters, current_user)
    data = PaginatedResponse.create(
        items=[CourseReadDTO.model_validate(item) for item in items], total_items=total, params=pagination
    )
    await service.attach_instructors(data.data)
    await service.attach_estimated_time(data.data)
    return data



@router.get(
    "/manage/{id}",
    response_model=ApiResponse[CourseManageDetailDTO],
    summary="Get a course by id for management, including drafts (admin or owning instructor)",
)
async def get_manage_course(
    id: uuid.UUID,
    layer: str = Query(
        "auto",
        pattern="^(auto|live|draft)$",
        description="auto (default): the open working copy when there is one, else live. "
        "live: what learners see. draft: the working copy (404 if none).",
    ),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CourseManageDetailDTO]:
    from app.core.config import settings
    from app.modules.governance.draft_service import DraftService
    from app.modules.governance.dto import CourseGovernanceDTO
    from app.modules.governance.presenter import summaries

    service = CourseService(db)
    course = await service.get_for_manage(id, current_user)
    drafts = DraftService(db)
    revision = await drafts.get_open_revision(course.id)
    # Edits only land in the working copy while governance is on, so that's
    # also the only time the manage view shows it.
    show_draft = settings.content_governance_enabled and drafts.is_cloned(revision) and layer != "live"
    if layer == "draft" and not show_draft:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This course has no draft working copy")
    sections = await CourseContentService(db).build_tree(
        course.id, manage=True, revision_id=revision.id if show_draft else None
    )
    course_read = CourseReadDTO.model_validate(course)
    if show_draft:
        # Pending edits to the course's own academic fields, shown in place.
        for field, value in (revision.course_changes or {}).items():
            if field in CourseReadDTO.model_fields:
                setattr(course_read, field, value)
    await service.attach_instructors([course_read])
    await service.attach_estimated_time([course_read])
    enrolled_ids, _ = await service.get_course_access_details(current_user, [course.id])
    course_read.is_enrolled = course.id in enrolled_ids
    await service.attach_progress_status([course_read], current_user)
    governance = CourseGovernanceDTO(
        governance_enabled=settings.content_governance_enabled,
        lifecycle=course.governance_status,
        current_version_label=course.current_version_label,
        layer="draft" if show_draft else "live",
        open_revision=(await summaries(db, [revision], {course.id: course}))[0] if revision else None,
    )
    data = CourseManageDetailDTO(**course_read.model_dump(), sections=sections, governance=governance)
    return ApiResponse(message="Course retrieved successfully", data=data)


@router.get(
    "/{slug}",
    response_model=ApiResponse[PublicCourseDetailDTO],
    summary="Get a published or Coming Soon course by slug (public)",
)
async def get_course_by_slug(
    slug: str, 
    current_user: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db)
) -> ApiResponse[PublicCourseDetailDTO]:
    service = CourseService(db)
    course = await service.get_by_slug_published(slug)
    await service.ensure_course_viewable(course, current_user)
    data = PublicCourseReadDTO.model_validate(course, from_attributes=True)
    await service.attach_instructors([data])
    await service.attach_estimated_time([data])

    is_enrolled = False
    has_access = False
    if current_user:
        enrolled_ids, access_ids = await service.get_course_access_details(current_user, [course.id])
        bookmark_ids = await service.get_bookmark_ids(current_user, [course.id])
        is_enrolled = course.id in enrolled_ids
        has_access = course.id in access_ids
        data.is_enrolled = is_enrolled
        data.has_access = has_access
        data.is_bookmarked = course.id in bookmark_ids
        await service.attach_progress_status([data], current_user)

    # The lessons of an unfinished course aren't ready to show.
    sections = (
        []
        if course.is_coming_soon and not is_enrolled
        else await CourseContentService(db).build_tree(course.id, manage=False, enrolled=is_enrolled)
    )
    
    response_data = PublicCourseDetailDTO(
        **data.model_dump(), 
        sections=sections
    )
    return ApiResponse(message="Course retrieved successfully", data=response_data)


@router.patch(
    "/{id}",
    response_model=ApiResponse[CourseReadDTO],
    summary="Update a course (admin or owning instructor)",
)
async def update_course(
    id: uuid.UUID,
    payload: CourseUpdateDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CourseReadDTO]:
    service = CourseService(db)
    course = await service.update(id, payload, current_user)
    data = CourseReadDTO.model_validate(course)
    await service.attach_instructors([data])
    await service.attach_estimated_time([data])
    return ApiResponse(message="Course updated successfully", data=data)


@router.patch(
    "/{id}/publish",
    response_model=ApiResponse[CourseReadDTO],
    summary="Publish or unpublish a course (admin or owning instructor)",
)
async def set_course_published(
    id: uuid.UUID,
    is_published: bool,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CourseReadDTO]:
    service = CourseService(db)
    course = await service.set_published(id, is_published, current_user)
    data = CourseReadDTO.model_validate(course)
    await service.attach_instructors([data])
    await service.attach_estimated_time([data])
    message = "Course published successfully" if is_published else "Course unpublished successfully"
    return ApiResponse(message=message, data=data)


@router.patch(
    "/{id}/coming-soon",
    response_model=ApiResponse[CourseReadDTO],
    summary="Show a course publicly as Coming Soon, or stop (admin or owning instructor)",
)
async def set_course_coming_soon(
    id: uuid.UUID,
    is_coming_soon: bool,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CourseReadDTO]:
    service = CourseService(db)
    course = await service.set_coming_soon(id, is_coming_soon, current_user)
    data = CourseReadDTO.model_validate(course)
    await service.attach_instructors([data])
    await service.attach_estimated_time([data])
    message = "Course is now shown as Coming Soon" if is_coming_soon else "Coming Soon label removed"
    return ApiResponse(message=message, data=data)


@router.delete(
    "/{id}",
    response_model=ApiResponse[None],
    summary="Delete a course (admin or owning instructor)",
)
async def delete_course(
    id: uuid.UUID,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseService(db).delete(id, current_user)
    return ApiResponse(message="Course deleted successfully")


# ---------------------------------------------------------------------------
# Quiz group content (nested quizzes)
# ---------------------------------------------------------------------------
#
# NOTE: these routes must stay registered before the "Sections" and "Items"
# routes below. Starlette matches routes in registration order, and
# "/{course_id}/sections/{section_id}" would otherwise greedily match paths
# like "/quiz-group/sections/{id}" (binding course_id="quiz-group"), causing
# a 422 UUID-parsing error instead of ever reaching these handlers.


@router.post(
    "/items/{item_id}/quiz-group/sections",
    response_model=ApiResponse[CourseQuizGroupSectionManageDTO],
    status_code=status.HTTP_201_CREATED,
    summary="Add a section (a nested quiz) to a quiz group item (admin or owning instructor)",
)
async def create_quiz_group_section(
    item_id: uuid.UUID,
    payload: QuizGroupSectionCreateDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CourseQuizGroupSectionManageDTO]:
    section = await CourseContentService(db).create_quiz_group_section(item_id, payload, current_user)
    data = CourseQuizGroupSectionManageDTO(
        id=section.id, title=section.title, order_index=section.order_index,
        questions_to_ask=section.questions_to_ask, questions=[],
    )
    return ApiResponse(message="Section created successfully", data=data)


@router.patch(
    "/quiz-group/sections/{section_id}",
    response_model=ApiResponse[None],
    summary="Update a quiz group section (admin or owning instructor)",
)
async def update_quiz_group_section(
    section_id: uuid.UUID,
    payload: QuizGroupSectionUpdateDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseContentService(db).update_quiz_group_section(section_id, payload, current_user)
    return ApiResponse(message="Section updated successfully")


@router.delete(
    "/quiz-group/sections/{section_id}",
    response_model=ApiResponse[None],
    summary="Delete a quiz group section (admin or owning instructor)",
)
async def delete_quiz_group_section(
    section_id: uuid.UUID,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseContentService(db).delete_quiz_group_section(section_id, current_user)
    return ApiResponse(message="Section deleted successfully")


@router.post(
    "/quiz-group/sections/{section_id}/questions",
    response_model=ApiResponse[CourseQuizQuestionManageDTO],
    status_code=status.HTTP_201_CREATED,
    summary="Add a question (with options) to a quiz group section's question pool "
    "(admin or owning instructor)",
)
async def create_quiz_group_question(
    section_id: uuid.UUID,
    payload: QuizQuestionCreateDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CourseQuizQuestionManageDTO]:
    question, created_options = await CourseContentService(db).create_question_in_group_section(
        section_id, payload, current_user
    )
    options = [
        CourseQuizOptionManageDTO(id=o.id, text=o.text, order_index=o.order_index, is_correct=o.is_correct)
        for o in created_options
    ]
    data = CourseQuizQuestionManageDTO(
        id=question.id, text=question.text, order_index=question.order_index,
        allow_multiple_answers=question.allow_multiple_answers,
        multi_answer_mode=question.multi_answer_mode, options=options,
    )
    return ApiResponse(message="Question created successfully", data=data)


@router.post(
    "/quiz-group/sections/{section_id}/ai-autocomplete",
    response_model=ApiResponse[QuizAIAutocompleteResponseDTO],
    summary="Upload a PDF/DOCX assessment and use a selected AI provider to generate quiz questions for a group section "
    "(admin or owning instructor)",
)
async def autocomplete_quiz_from_document_for_group_section(
    section_id: uuid.UUID,
    file: UploadFile = File(...),
    question_count: int = Form(default=10, ge=1, le=50),
    options_per_question: int = Form(default=4, ge=2, le=6),
    persist: bool = Form(default=True),
    provider: AssessmentAIProviderEnum = Form(default=AssessmentAIProviderEnum.DEEPSEEK),
    model: str | None = Form(default=None, min_length=1, max_length=100),
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[QuizAIAutocompleteResponseDTO]:
    data = await CourseContentService(db).autocomplete_quiz_from_document_for_group_section(
        section_id,
        file_name=file.filename or "assessment",
        content_type=file.content_type,
        file_bytes=await file.read(),
        question_count=question_count,
        options_per_question=options_per_question,
        persist=persist,
        provider=provider,
        model=model,
        current_user=current_user,
    )
    return ApiResponse(message="Quiz generated successfully", data=data)


@router.post(
    "/quiz-group/sections/{section_id}/ai-generate",
    response_model=ApiResponse[QuizAIGenerateResponseDTO],
    summary="Use a selected AI provider to generate quiz questions from instructor-provided topics for a group section "
    "(admin or owning instructor)",
)
async def generate_quiz_from_prompt_for_group_section(
    section_id: uuid.UUID,
    payload: QuizAIGenerateRequestDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[QuizAIGenerateResponseDTO]:
    data = await CourseContentService(db).generate_quiz_from_prompt_for_group_section(
        section_id, payload, current_user
    )
    return ApiResponse(message="Quiz generated successfully", data=data)


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


@router.post(
    "/{course_id}/sections",
    response_model=ApiResponse[CourseSectionManageReadDTO],
    status_code=status.HTTP_201_CREATED,
    summary="Add a curriculum section to a course (admin or owning instructor)",
)
async def create_section(
    course_id: uuid.UUID,
    payload: CourseSectionCreateDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CourseSectionManageReadDTO]:
    section = await CourseContentService(db).create_section(course_id, payload, current_user)
    return ApiResponse(
        message="Section created successfully",
        data=CourseSectionManageReadDTO(
            id=section.id, created_at=section.created_at, course_id=section.course_id,
            title=section.title, order_index=section.order_index, items=[],
        ),
    )


@router.patch(
    "/{course_id}/sections/reorder",
    response_model=ApiResponse[None],
    summary="Reorder sections within a course (admin or owning instructor)",
)
async def reorder_sections(
    course_id: uuid.UUID,
    payload: CourseSectionReorderDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseContentService(db).reorder_sections(course_id, payload, current_user)
    return ApiResponse(message="Sections reordered successfully")


@router.patch(
    "/{course_id}/sections/{section_id}",
    response_model=ApiResponse[CourseSectionManageReadDTO],
    summary="Update a section (admin or owning instructor)",
)
async def update_section(
    course_id: uuid.UUID,
    section_id: uuid.UUID,
    payload: CourseSectionUpdateDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CourseSectionManageReadDTO]:
    section = await CourseContentService(db).update_section(course_id, section_id, payload, current_user)
    return ApiResponse(
        message="Section updated successfully",
        data=CourseSectionManageReadDTO(
            id=section.id, created_at=section.created_at, course_id=section.course_id,
            title=section.title, order_index=section.order_index, items=[],
        ),
    )


@router.delete(
    "/{course_id}/sections/{section_id}",
    response_model=ApiResponse[None],
    summary="Delete a section (admin or owning instructor)",
)
async def delete_section(
    course_id: uuid.UUID,
    section_id: uuid.UUID,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseContentService(db).delete_section(course_id, section_id, current_user)
    return ApiResponse(message="Section deleted successfully")


# ---------------------------------------------------------------------------
# Items (quiz / document / video)
# ---------------------------------------------------------------------------


class ItemCreateResponseDTO(CourseItemManageReadDTO):
    video_upload: VideoUploadCredentialsDTO | None = None
    document_upload: DocumentUploadCredentialsDTO | None = None
    scorm_upload: ScormUploadCredentialsDTO | None = None


@router.post(
    "/{course_id}/sections/{section_id}/items",
    response_model=ApiResponse[ItemCreateResponseDTO],
    status_code=status.HTTP_201_CREATED,
    summary="Add a curriculum item (quiz/document/video/link/SCORM package) to a section. For "
    "VIDEO/DOCUMENT/SCORM types the response includes the upload credentials the frontend uses "
    "to upload directly to Bunny Stream / Cloudflare R2.",
)
async def create_item(
    course_id: uuid.UUID,
    section_id: uuid.UUID,
    payload: CourseItemCreateDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ItemCreateResponseDTO]:
    item, video_credentials, document_credentials, scorm_credentials = await CourseContentService(db).create_item(
        course_id, section_id, payload, current_user
    )
    data = ItemCreateResponseDTO(
        id=item.id,
        created_at=item.created_at,
        section_id=item.section_id,
        title=item.title,
        item_type=item.item_type,
        order_index=item.order_index,
        is_preview=item.is_preview,
        estimated_minutes=item.estimated_minutes,
        item_description=item.item_description,
        video_upload=video_credentials,
        document_upload=document_credentials,
        scorm_upload=scorm_credentials,
    )
    return ApiResponse(message="Item created successfully", data=data)


@router.patch(
    "/items/{item_id}",
    response_model=ApiResponse[None],
    summary="Update a curriculum item's title/order/preview flag, and (depending on the "
    "item's type) its document downloadable flag or link url/label/description "
    "(admin or owning instructor)",
)
async def update_item(
    item_id: uuid.UUID,
    payload: CourseItemUpdateDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseContentService(db).update_item(item_id, payload, current_user)
    return ApiResponse(message="Item updated successfully")


@router.delete(
    "/items/{item_id}",
    response_model=ApiResponse[None],
    summary="Delete a curriculum item (admin or owning instructor)",
)
async def delete_item(
    item_id: uuid.UUID,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseContentService(db).delete_item(item_id, current_user)
    return ApiResponse(message="Item deleted successfully")


@router.patch(
    "/{course_id}/sections/{section_id}/items/reorder",
    response_model=ApiResponse[None],
    summary="Reorder items within a section (admin or owning instructor)",
)
async def reorder_items(
    course_id: uuid.UUID,
    section_id: uuid.UUID,
    payload: CourseItemReorderDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseContentService(db).reorder_items(course_id, section_id, payload, current_user)
    return ApiResponse(message="Items reordered successfully")


# ---------------------------------------------------------------------------
# Document content
# ---------------------------------------------------------------------------


@router.post(
    "/items/{item_id}/document/finalize",
    response_model=ApiResponse[None],
    summary="Confirm a document upload to R2 completed (admin or owning instructor)",
)
async def finalize_document(
    item_id: uuid.UUID,
    payload: DocumentFinalizeDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseContentService(db).finalize_document(item_id, payload, current_user)
    return ApiResponse(message="Document finalized successfully")


@router.get(
    "/{slug}/items/{item_id}/download",
    response_model=ApiResponse[dict],
    summary="Get a fresh, short-lived download URL for a course document (public)",
)
async def get_document_download_url(
    slug: str,
    item_id: uuid.UUID,
    current_user: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    url = await CourseContentService(db).get_document_download_url(slug, item_id, current_user)
    return ApiResponse(message="Download URL generated successfully", data={"download_url": url})


@router.get(
    "/{slug}/items/{item_id}/preview",
    response_model=ApiResponse[PublicItemPreviewDTO],
    summary="Open a free-preview item from the public course page (public). Documents get a "
    "short-lived inline view URL; SCORM packages get a preview-mode launch URL, so nothing is saved.",
)
async def get_public_item_preview(
    slug: str,
    item_id: uuid.UUID,
    current_user: User | None = Depends(get_current_user_optional),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[PublicItemPreviewDTO]:
    data = await CourseContentService(db).get_public_preview(slug, item_id, current_user)
    return ApiResponse(message="Preview ready", data=data)


# ---------------------------------------------------------------------------
# SCORM / interactive package content
# ---------------------------------------------------------------------------


@router.post(
    "/items/{item_id}/scorm/finalize",
    response_model=ApiResponse[CourseItemManageReadDTO],
    summary="Confirm a SCORM / interactive package zip reached R2, then validate and unpack it "
    "so it can be played (admin or owning instructor). Returns the refreshed item.",
)
async def finalize_scorm(
    item_id: uuid.UUID,
    payload: ScormFinalizeDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CourseItemManageReadDTO]:
    service = CourseContentService(db)
    item, package = await service.finalize_scorm(item_id, payload, current_user)
    data = CourseItemManageReadDTO(
        id=item.id,
        created_at=item.created_at,
        section_id=item.section_id,
        title=item.title,
        item_type=item.item_type,
        order_index=item.order_index,
        is_preview=item.is_preview,
        estimated_minutes=item.estimated_minutes,
        item_description=item.item_description,
        scorm=service.map_scorm_package(package, manage=True),
    )
    return ApiResponse(message="Package uploaded and ready", data=data)


@router.post(
    "/items/{item_id}/scorm/refresh-upload",
    response_model=ApiResponse[ScormUploadCredentialsDTO],
    summary="Issue upload credentials for a replacement package zip on an existing SCORM item "
    "(admin or owning instructor). Call /scorm/finalize again once the PUT completes.",
)
async def refresh_scorm_upload(
    item_id: uuid.UUID,
    file_name: str = Query(min_length=1, max_length=255),
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ScormUploadCredentialsDTO]:
    credentials = await CourseContentService(db).refresh_scorm_upload(item_id, file_name, current_user)
    return ApiResponse(message="Upload credentials issued", data=credentials)


@router.get(
    "/items/{item_id}/scorm/preview",
    response_model=ApiResponse[ScormLaunchDTO],
    summary="Get a short-lived launch URL to preview a SCORM / interactive package as a learner "
    "would, in browse mode - nothing is saved (admin or owning instructor)",
)
async def preview_scorm(
    item_id: uuid.UUID,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ScormLaunchDTO]:
    data = await CourseContentService(db).get_scorm_preview_launch(item_id, current_user)
    return ApiResponse(message="Preview launch URL generated", data=data)


# ---------------------------------------------------------------------------
# Video content
# ---------------------------------------------------------------------------


@router.post(
    "/items/{item_id}/video/refresh-upload",
    response_model=ApiResponse[VideoUploadCredentialsDTO],
    summary="Re-issue TUS upload credentials for a video item (admin or owning instructor)",
)
async def refresh_video_upload(
    item_id: uuid.UUID,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[VideoUploadCredentialsDTO]:
    credentials = await CourseContentService(db).refresh_video_upload(item_id, current_user)
    return ApiResponse(message="Upload credentials refreshed successfully", data=credentials)


# ---------------------------------------------------------------------------
# Live session content
# ---------------------------------------------------------------------------


@router.post(
    "/items/{item_id}/live-session/join",
    response_model=ApiResponse[LiveSessionJoinDTO],
    summary="Get an authenticated join URL for a live session, hosted on daily.co's own "
    "page (not embedded in-app) - enrolled students or the owning instructor/admin only, "
    "within the session's join window",
)
async def join_live_session(
    item_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[LiveSessionJoinDTO]:
    join_info = await LiveSessionService(db).get_join_info(item_id, current_user)
    return ApiResponse(message="Join credentials generated successfully", data=join_info)


@router.post(
    "/items/{item_id}/live-session/guests",
    response_model=ApiResponse[list[LiveSessionExternalInviteReadDTO]],
    summary="Invite guest/external attendees (no platform account required) to a live "
    "session - works whether the session has started or not, as long as it hasn't "
    "ended (admin or the course's owning instructor only)",
)
async def invite_live_session_guests(
    item_id: uuid.UUID,
    payload: LiveSessionExternalInviteBulkCreateDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[LiveSessionExternalInviteReadDTO]]:
    invites = await LiveSessionService(db).invite_external_guests(
        item_id, current_user, [(i.email, i.name) for i in payload.invites]
    )
    return ApiResponse(
        message="Guest invites sent successfully",
        data=[LiveSessionExternalInviteReadDTO.model_validate(i) for i in invites],
    )


@router.get(
    "/items/{item_id}/live-session/guests",
    response_model=ApiResponse[list[LiveSessionExternalInviteReadDTO]],
    summary="List guest/external invites for a live session (admin or the course's "
    "owning instructor only)",
)
async def list_live_session_guests(
    item_id: uuid.UUID,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[LiveSessionExternalInviteReadDTO]]:
    invites = await LiveSessionService(db).list_external_invites(item_id, current_user)
    return ApiResponse(
        message="Guest invites retrieved successfully",
        data=[LiveSessionExternalInviteReadDTO.model_validate(i) for i in invites],
    )


@router.delete(
    "/items/{item_id}/live-session/guests/{invite_id}",
    summary="Revoke a guest/external invite (admin or the course's owning instructor only)",
)
async def revoke_live_session_guest(
    item_id: uuid.UUID,
    invite_id: uuid.UUID,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await LiveSessionService(db).revoke_external_invite(item_id, invite_id, current_user)
    return ApiResponse(message="Guest invite revoked successfully")


@router.get(
    "/live-session/guest-join",
    response_model=ApiResponse[LiveSessionExternalJoinDTO],
    summary="Exchange a guest invite token for a join URL (public, no auth or "
    "platform account required)",
)
async def join_live_session_as_guest(
    token: str,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[LiveSessionExternalJoinDTO]:
    join_info = await LiveSessionService(db).get_external_join_info(token)
    return ApiResponse(message="Join credentials generated successfully", data=join_info)


# ---------------------------------------------------------------------------
# Cron (QStash)
# ---------------------------------------------------------------------------


@router.post(
    "/cron/live-session-reminder",
    summary="Cron endpoint that sends the pre-session reminder email to enrolled "
    "students (via QStash)",
    include_in_schema=False,
)
async def live_session_reminder_cron(
    raw_body: bytes = Depends(verify_qstash_signature),
    db: AsyncSession = Depends(get_db),
) -> dict:
    payload = json.loads(raw_body)
    live_session_id = uuid.UUID(payload["live_session_id"])
    await LiveSessionService(db).run_reminder(live_session_id)
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Quiz content
# ---------------------------------------------------------------------------


@router.post(
    "/items/{item_id}/quiz/questions",
    response_model=ApiResponse[CourseQuizQuestionManageDTO],
    status_code=status.HTTP_201_CREATED,
    summary="Add a question (with options) to a quiz item (admin or owning instructor)",
)
async def create_quiz_question(
    item_id: uuid.UUID,
    payload: QuizQuestionCreateDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CourseQuizQuestionManageDTO]:
    question, created_options = await CourseContentService(db).create_question(item_id, payload, current_user)
    options = [
        CourseQuizOptionManageDTO(id=o.id, text=o.text, order_index=o.order_index, is_correct=o.is_correct)
        for o in created_options
    ]
    data = CourseQuizQuestionManageDTO(
        id=question.id, text=question.text, order_index=question.order_index,
        allow_multiple_answers=question.allow_multiple_answers,
        multi_answer_mode=question.multi_answer_mode, options=options,
    )
    return ApiResponse(message="Question created successfully", data=data)


@router.post(
    "/items/{item_id}/quiz/ai-autocomplete",
    response_model=ApiResponse[QuizAIAutocompleteResponseDTO],
    summary="Upload a PDF/DOCX assessment and use a selected AI provider to generate quiz questions "
    "(admin or owning instructor)",
)
async def autocomplete_quiz_from_document(
    item_id: uuid.UUID,
    file: UploadFile = File(...),
    question_count: int = Form(default=10, ge=1, le=50),
    options_per_question: int = Form(default=4, ge=2, le=6),
    persist: bool = Form(default=True),
    provider: AssessmentAIProviderEnum = Form(default=AssessmentAIProviderEnum.DEEPSEEK),
    model: str | None = Form(default=None, min_length=1, max_length=100),
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[QuizAIAutocompleteResponseDTO]:
    data = await CourseContentService(db).autocomplete_quiz_from_document(
        item_id,
        file_name=file.filename or "assessment",
        content_type=file.content_type,
        file_bytes=await file.read(),
        question_count=question_count,
        options_per_question=options_per_question,
        persist=persist,
        provider=provider,
        model=model,
        current_user=current_user,
    )
    return ApiResponse(message="Quiz generated successfully", data=data)


@router.post(
    "/items/{item_id}/quiz/ai-generate",
    response_model=ApiResponse[QuizAIGenerateResponseDTO],
    summary="Use a selected AI provider to generate quiz questions from instructor-provided topics "
    "(admin or owning instructor)",
)
async def generate_quiz_from_prompt(
    item_id: uuid.UUID,
    payload: QuizAIGenerateRequestDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[QuizAIGenerateResponseDTO]:
    data = await CourseContentService(db).generate_quiz_from_prompt(item_id, payload, current_user)
    return ApiResponse(message="Quiz generated successfully", data=data)


@router.patch(
    "/quiz/questions/{question_id}",
    response_model=ApiResponse[None],
    summary="Update a quiz question (admin or owning instructor)",
)
async def update_quiz_question(
    question_id: uuid.UUID,
    payload: QuizQuestionUpdateDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseContentService(db).update_question(question_id, payload, current_user)
    return ApiResponse(message="Question updated successfully")


@router.delete(
    "/quiz/questions/{question_id}",
    response_model=ApiResponse[None],
    summary="Delete a quiz question (admin or owning instructor)",
)
async def delete_quiz_question(
    question_id: uuid.UUID,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseContentService(db).delete_question(question_id, current_user)
    return ApiResponse(message="Question deleted successfully")


@router.post(
    "/quiz/questions/{question_id}/options",
    response_model=ApiResponse[CourseQuizOptionManageDTO],
    status_code=status.HTTP_201_CREATED,
    summary="Add an option to a quiz question (admin or owning instructor)",
)
async def create_quiz_option(
    question_id: uuid.UUID,
    payload: QuizOptionCreateDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CourseQuizOptionManageDTO]:
    option = await CourseContentService(db).create_option(question_id, payload, current_user)
    data = CourseQuizOptionManageDTO(
        id=option.id, text=option.text, order_index=option.order_index, is_correct=option.is_correct
    )
    return ApiResponse(message="Option created successfully", data=data)


@router.patch(
    "/quiz/options/{option_id}",
    response_model=ApiResponse[None],
    summary="Update a quiz option (admin or owning instructor)",
)
async def update_quiz_option(
    option_id: uuid.UUID,
    payload: QuizOptionUpdateDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseContentService(db).update_option(option_id, payload, current_user)
    return ApiResponse(message="Option updated successfully")


@router.delete(
    "/quiz/options/{option_id}",
    response_model=ApiResponse[None],
    summary="Delete a quiz option (admin or owning instructor)",
)
async def delete_quiz_option(
    option_id: uuid.UUID,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseContentService(db).delete_option(option_id, current_user)
    return ApiResponse(message="Option deleted successfully")


# Question/option updates, deletes, and option creation reuse the standalone-quiz
# endpoints above (create_quiz_question's siblings) - they operate on question_id/
# option_id directly and resolve ownership via the question's assessment_id
# regardless of whether it belongs to a standalone quiz or a quiz group section.


# ---------------------------------------------------------------------------
# Assessment settings (quiz/essay/quiz-group - shared)
# ---------------------------------------------------------------------------


@router.patch(
    "/items/{item_id}/assessment",
    response_model=ApiResponse[None],
    summary="Update assessment settings: due date, and quiz (max attempts/pass mark/"
    "show result) or essay (question/description/submission mode) or quiz-group "
    "(max attempts/pass mark/show result/time limit) settings (admin or owning instructor)",
)
async def update_assessment_settings(
    item_id: uuid.UUID,
    payload: CourseAssessmentUpdateDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseContentService(db).update_assessment_settings(item_id, payload, current_user)
    return ApiResponse(message="Assessment settings updated successfully")


# ---------------------------------------------------------------------------
# Essay grading (admin or owning instructor)
# ---------------------------------------------------------------------------


@router.get(
    "/items/{item_id}/essay/submissions",
    response_model=PaginatedResponse[EssaySubmissionListItemDTO],
    summary="List student submissions for an essay item (admin or owning instructor)",
)
async def list_essay_submissions(
    item_id: uuid.UUID,
    pagination: PaginationParams = Depends(),
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[EssaySubmissionListItemDTO]:
    items, total = await CourseContentService(db).list_essay_submissions(item_id, pagination, current_user)
    return PaginatedResponse.create(items=items, total_items=total, params=pagination)


@router.get(
    "/items/{item_id}/quiz/attempts",
    response_model=PaginatedResponse[QuizAttemptReviewDTO],
    summary="Learners' attempts at a quiz or quiz group, each as the learner saw it "
    "(AI-reworded on retries) with their answers (admin or the course's markers)",
)
async def list_quiz_attempts(
    item_id: uuid.UUID,
    pagination: PaginationParams = Depends(),
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[QuizAttemptReviewDTO]:
    items, total = await CourseContentService(db).list_quiz_attempts(item_id, pagination, current_user)
    return PaginatedResponse.create(items=items, total_items=total, params=pagination)


@router.post(
    "/items/{item_id}/essay/submissions/{user_id}/grade",
    response_model=ApiResponse[None],
    summary="Score a student's essay submission and optionally publish the result "
    "(admin or owning instructor)",
)
async def grade_essay_submission(
    item_id: uuid.UUID,
    user_id: uuid.UUID,
    payload: EssayGradeDTO,
    current_user: User = Depends(get_current_content_staff),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    await CourseContentService(db).grade_essay_submission(item_id, user_id, payload, current_user)
    return ApiResponse(message="Essay graded successfully")

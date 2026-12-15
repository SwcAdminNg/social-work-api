import uuid
from datetime import datetime, timezone
from typing import Sequence, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.pagination import PaginationParams
from app.modules.cart.repository import CartRepository
from app.modules.certificate.service import CertificateService
from app.modules.community.service import CommunityService
from app.modules.course.dto import CourseProgressStatusEnum
from app.modules.course.repository import CourseRepository
from app.modules.course.review_entity import CourseReview
from app.modules.learning.entity import QuizAttempt
from app.modules.learning.repository import LearningRepository
from app.modules.learning.service import LearningService
from app.modules.notification.repository import NotificationRepository
from app.modules.payment.repository import PaymentRepository
from app.modules.payment.schema import CurrentSubscriptionResponse, SubscriptionPlanResponse
from app.modules.payment.service import PaymentService
from app.modules.support.repository import SupportTicketRepository
from app.modules.user.activity_entity import ActivityLog
from app.modules.user.dashboard_dto import (
    ActivityLogDTO,
    ContinueLearningItemDTO,
    DashboardCountsDTO,
    DashboardOverviewDTO,
    UserStatsDTO,
)
from app.modules.user.entity import User


class DashboardService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_user_stats(self, user_id: uuid.UUID) -> UserStatsDTO:
        # 1. Courses by progress. Deleted courses are left out, as in the My Courses list.
        course_repo = CourseRepository(self.db)
        by_status, completion_rate = await course_repo.enrolled_summary(user_id)

        # 2. Quizzes Attempted
        quizzes_stmt = select(func.count()).select_from(QuizAttempt).where(
            QuizAttempt.user_id == user_id
        )
        quizzes_attempted = (await self.db.execute(quizzes_stmt)).scalar_one()

        # 3. Total Reviews
        reviews_stmt = select(func.count()).select_from(CourseReview).where(
            CourseReview.user_id == user_id,
            CourseReview.is_hidden == False
        )
        total_reviews = (await self.db.execute(reviews_stmt)).scalar_one()

        # 4. Saved courses
        bookmarked_courses = await course_repo.count_bookmarked(user_id)

        return UserStatsDTO(
            total_courses_enrolled=sum(by_status.values()),
            quizzes_attempted=quizzes_attempted,
            completion_rate=completion_rate,
            total_reviews=total_reviews,
            in_process_courses=by_status[CourseProgressStatusEnum.IN_PROGRESS],
            completed_courses=by_status[CourseProgressStatusEnum.COMPLETED],
            not_started_courses=by_status[CourseProgressStatusEnum.NOT_STARTED],
            bookmarked_courses=bookmarked_courses,
        )

    async def list_recent_activity(
        self, user_id: uuid.UUID, pagination: PaginationParams
    ) -> Tuple[Sequence[ActivityLog], int]:
        base_stmt = select(ActivityLog).where(ActivityLog.user_id == user_id)
        
        count_stmt = select(func.count()).select_from(base_stmt.subquery())
        total = (await self.db.execute(count_stmt)).scalar_one()

        stmt = (
            base_stmt
            .order_by(ActivityLog.created_at.desc())
            .offset(pagination.offset)
            .limit(pagination.limit)
        )
        items = (await self.db.execute(stmt)).scalars().all()

        return items, total

    async def get_counts(self, user: User) -> DashboardCountsDTO:
        unread_community = await CommunityService(self.db).get_unread_count(user)
        return DashboardCountsDTO(
            unread_notifications_count=await NotificationRepository(self.db).count_unread(user.id),
            unread_community_messages_count=unread_community.total_unread,
            open_support_tickets_count=await SupportTicketRepository(self.db).count_open_for_user(user.id),
            cart_item_count=len(await CartRepository(self.db).list_for_user(user.id)),
        )

    async def get_overview(self, user: User, limit: int = 5) -> DashboardOverviewDTO:
        """Composes every "above the fold" dashboard section in one call. Each
        section is also independently available as its own (paginated) endpoint
        for a "view all" - this just avoids the frontend firing off ~8 parallel
        requests on every dashboard load."""
        user_id = user.id

        stats = await self.get_user_stats(user_id)

        # Continue learning: most-recently-accessed enrolled courses, excluding
        # ones already completed (those belong in the certificates section
        # instead). Over-fetch a bit since completed courses get filtered out.
        learning_repo = LearningRepository(self.db)
        rows, _ = await learning_repo.get_enrolled_courses_with_progress(
            user_id, PaginationParams(page=1, page_size=limit * 3)
        )
        in_progress = [(course, progress) for course, progress in rows if not progress.is_completed][:limit]
        resume_points = await learning_repo.get_course_resume_points(
            user_id, [course.id for course, _ in in_progress]
        )
        continue_learning = [
            ContinueLearningItemDTO(
                course_id=course.id,
                title=course.title,
                slug=course.slug,
                thumbnail_url=course.thumbnail_url,
                progress_percent=progress.progress_percent,
                last_accessed_at=progress.last_accessed_at,
                **resume_points.get(course.id, {}),
            )
            for course, progress in in_progress
        ]

        upcoming_live_sessions, _ = await LearningService(self.db).list_user_live_sessions(
            user_id, PaginationParams(page=1, page_size=limit), start_date=datetime.now(timezone.utc)
        )

        recent_certificates, _ = await CertificateService(self.db).list_my_certificates(
            user, PaginationParams(page=1, page_size=limit)
        )

        recent_activity_items, _ = await self.list_recent_activity(user_id, PaginationParams(page=1, page_size=limit))

        unread_notifications_count = await NotificationRepository(self.db).count_unread(user_id)
        unread_community = await CommunityService(self.db).get_unread_count(user)
        open_support_tickets_count = await SupportTicketRepository(self.db).count_open_for_user(user_id)
        cart_item_count = len(await CartRepository(self.db).list_for_user(user_id))

        subscription = None
        sub = await PaymentService(self.db).get_current_subscription(user_id)
        if sub is not None:
            plan = await PaymentRepository(self.db).get_plan_by_id(sub.plan_id)
            subscription = CurrentSubscriptionResponse(
                id=sub.id,
                plan_id=sub.plan_id,
                start_date=sub.start_date,
                end_date=sub.end_date,
                is_active=sub.is_active,
                auto_renew=sub.auto_renew,
                pending_plan_id=sub.pending_plan_id,
                plan=SubscriptionPlanResponse.model_validate(plan, from_attributes=True) if plan else None,
            )

        return DashboardOverviewDTO(
            stats=stats,
            continue_learning=continue_learning,
            upcoming_live_sessions=upcoming_live_sessions,
            recent_certificates=recent_certificates,
            recent_activity=[ActivityLogDTO.model_validate(a) for a in recent_activity_items],
            unread_notifications_count=unread_notifications_count,
            unread_community_messages_count=unread_community.total_unread,
            open_support_tickets_count=open_support_tickets_count,
            cart_item_count=cart_item_count,
            subscription=subscription,
        )

# Import every entity module here so SQLAlchemy registers it on Base.metadata
# before Alembic's autogenerate (or app startup) inspects it.

from app.modules.auth.entity import PasswordResetToken, RefreshToken  # noqa: F401
from app.modules.contact_us.entity import ContactUsMessage  # noqa: F401
from app.modules.passkey.entity import PasskeyCredential  # noqa: F401
from app.modules.course.content_entity import (  # noqa: F401
    CourseAssessment,
    CourseDocument,
    CourseEssaySettings,
    CourseLink,
    CourseLiveSession,
    CourseQuizGroupSection,
    CourseQuizGroupSettings,
    CourseQuizOption,
    CourseQuizQuestion,
    CourseQuizSettings,
    CourseScormPackage,
    CourseVideo,
    LiveSessionExternalInvite,
)
from app.modules.course.entity import Course, CourseCatalog, CourseItem, CourseSection  # noqa: F401
from app.modules.course.access_entity import UserCourseAccess  # noqa: F401
from app.modules.course.bookmark_entity import CourseBookmark  # noqa: F401
from app.modules.course.instructor_entity import CourseInstructor, CourseSectionInstructor  # noqa: F401
from app.modules.course.review_entity import CourseReview  # noqa: F401
from app.modules.payment.entity import SavedCard, SubscriptionPlan, Transaction, TransactionItem, UserSubscription  # noqa: F401
from app.modules.coupon.entity import Coupon, CouponRedemption  # noqa: F401
from app.modules.cart.entity import CartItem  # noqa: F401
from app.modules.user.entity import User  # noqa: F401
from app.modules.user.activity_entity import ActivityLog  # noqa: F401
from app.modules.learning.entity import (  # noqa: F401
    EssaySubmission,
    PendingQuizVersion,
    QuizAttempt,
    QuizGroupAttempt,
    UserCourseProgress,
    UserItemProgress,
    UserScormProgress,
)
from app.modules.certificate.entity import Certificate, CertificateTemplate  # noqa: F401
from app.modules.group.entity import Group, GroupMembership  # noqa: F401
from app.modules.support.entity import FAQCategory, FAQItem, SupportMessage, SupportTicket  # noqa: F401
from app.modules.resource.entity import Resource  # noqa: F401
from app.modules.community.entity import (  # noqa: F401
    Community,
    CommunityMembership,
    CommunityMessage,
    CommunityRead,
)
from app.modules.notification.entity import Notification  # noqa: F401
from app.modules.governance.entity import (  # noqa: F401
    CourseRevision,
    CourseVersion,
    GovernanceAuditLog,
    GovernanceSettings,
    ReviewComment,
    ReviewDecision,
    ReviewEvidence,
    ReviewStage,
    RevisionContributor,
    StaffRoleAssignment,
)
from app.modules.marking.entity import EssayMark  # noqa: F401
from app.modules.jad_ai.entity import JadCacheEntry, JadConversation, JadItemContext, JadMessage  # noqa: F401

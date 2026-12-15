import logging
import re
import uuid
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.email import email_service
from app.modules.coupon.entity import Coupon
from app.modules.coupon.service import CouponService
from app.modules.course.access_entity import CourseAccessGrantedViaEnum, UserCourseAccess
from app.modules.course.repository import CourseRepository
from app.modules.payment.entity import (
    PaymentGatewayEnum,
    SavedCard,
    SubscriptionPlan,
    Transaction,
    TransactionStatusEnum,
    TransactionTypeEnum,
    UserSubscription,
)
from app.modules.payment.paystack_gateway import PaystackGateway
from app.modules.payment.receipt_renderer import render_payment_receipt_pdf
from app.modules.payment.repository import PaymentRepository
from app.modules.payment.schema import ChargeSavedCardRequest, InitializePaymentRequest, SubscriptionPlanCreateDTO, SubscriptionPlanUpdateDTO
from app.modules.notification.service import NotificationService
from app.modules.user.activity_entity import ActivityTypeEnum
from app.modules.user.activity_service import ActivityService
from app.modules.user.entity import User, UserTypeEnum

logger = logging.getLogger(__name__)


class PaymentService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.repo = PaymentRepository(session)
        self.course_repo = CourseRepository(session)
        self.activity_service = ActivityService(session)
        self.coupon_service = CouponService(session)
        
    def _get_gateway(self, gateway_type: PaymentGatewayEnum):
        if gateway_type == PaymentGatewayEnum.PAYSTACK:
            return PaystackGateway()
        raise NotImplementedError(f"Gateway {gateway_type} not implemented")

    def _generate_reference(self) -> str:
        return f"TXN_{secrets.token_hex(12).upper()}"

    def _compute_tax(self, taxable_amount: float) -> tuple[float, float, float]:
        """Applies Nigeria VAT to a discounted subtotal. Returns
        (tax_rate, tax_amount, total_amount_including_tax)."""
        tax_rate = settings.tax_rate
        tax_amount = round(taxable_amount * tax_rate, 2)
        return tax_rate, tax_amount, round(taxable_amount + tax_amount, 2)

    async def create_plan(self, payload: SubscriptionPlanCreateDTO) -> SubscriptionPlan:
        plan = SubscriptionPlan(**payload.model_dump())
        self.session.add(plan)
        await self.session.commit()
        return plan

    async def update_plan(self, plan_id: uuid.UUID, payload: SubscriptionPlanUpdateDTO) -> SubscriptionPlan:
        plan = await self.repo.get_plan_by_id(plan_id)
        if not plan:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Plan not found")
        for field, value in payload.model_dump(exclude_unset=True).items():
            setattr(plan, field, value)
        await self.session.commit()
        return plan

    async def delete_plan(self, plan_id: uuid.UUID) -> None:
        plan = await self.repo.get_plan_by_id(plan_id)
        if not plan:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Plan not found")
        plan.is_active = False # Soft delete
        await self.session.commit()

    @staticmethod
    def _ensure_open_for_enrolment(course) -> None:
        """Never take money for a course the buyer couldn't open."""
        if course.is_coming_soon:
            raise HTTPException(status.HTTP_409_CONFLICT, "This course is coming soon and isn't open for enrolment yet")
        if not course.is_published:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Course not found")

    async def initialize_payment(self, payload: InitializePaymentRequest, user: User) -> dict:
        amount = 0.0
        subtotal_amount: float | None = None
        discount_amount = 0.0
        coupon_id = None

        # Validate related ID
        if payload.transaction_type == TransactionTypeEnum.COURSE_PURCHASE:
            if not payload.related_id:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "related_id (course ID) is required for course purchase")
            course = await self.course_repo.get_by_id(payload.related_id)
            if not course:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Course not found")
            self._ensure_open_for_enrolment(course)
            if course.price is None:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Course is free, no payment required")
            amount = float(course.price)
            subtotal_amount = amount

            if payload.coupon_code:
                application = await self.coupon_service.validate_and_compute(payload.coupon_code, user, [course])
                coupon_id = application.coupon.id
                discount_amount = application.discount_amount
                amount = application.total_amount

        elif payload.transaction_type == TransactionTypeEnum.SUBSCRIPTION:
            if not payload.related_id:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "related_id (plan ID) is required for subscription")
            plan = await self.repo.get_plan_by_id(payload.related_id)
            if not plan:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Plan not found")
            amount = float(plan.price)
            subtotal_amount = amount

        tax_rate, tax_amount, amount = self._compute_tax(amount)

        reference = self._generate_reference()
        gateway = self._get_gateway(payload.gateway)

        metadata = {
            "user_id": str(user.id),
            "transaction_type": payload.transaction_type.value,
            "related_id": str(payload.related_id) if payload.related_id else None,
            "save_card": payload.save_card,
            "coupon_code": payload.coupon_code,
        }

        # Call gateway API
        gateway_response = await gateway.initialize_transaction(
            amount=amount,
            email=user.email,
            reference=reference,
            metadata=metadata
        )

        # Create pending transaction
        transaction = Transaction(
            user_id=user.id,
            amount=amount,
            subtotal_amount=subtotal_amount,
            discount_amount=discount_amount,
            tax_rate=tax_rate,
            tax_amount=tax_amount,
            coupon_id=coupon_id,
            reference=reference,
            gateway=payload.gateway,
            status=TransactionStatusEnum.PENDING,
            transaction_type=payload.transaction_type,
            related_id=payload.related_id,
        )
        self.session.add(transaction)
        await self.session.commit()

        return gateway_response

    async def checkout_cart(
        self, user: User, coupon_code: str | None, gateway_type: PaymentGatewayEnum, save_card: bool
    ) -> dict:
        from sqlalchemy import select

        from app.modules.cart.repository import CartRepository

        cart_items = await CartRepository(self.session).list_for_user(user.id)
        if not cart_items:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Your cart is empty")

        course_ids = [item.course_id for item in cart_items]
        courses_by_id = {c.id: c for c in await self.course_repo.get_many_by_ids(course_ids)}
        if len(courses_by_id) != len(course_ids):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "One or more items in your cart no longer exist - please refresh your cart"
            )

        ordered_courses = [courses_by_id[cid] for cid in course_ids]
        for course in ordered_courses:
            if not course.is_open_for_enrolment or course.price is None:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    f"'{course.title}' is no longer available for purchase - please remove it from your cart",
                )

        owned_stmt = select(UserCourseAccess.course_id).where(
            UserCourseAccess.user_id == user.id, UserCourseAccess.course_id.in_(course_ids)
        )
        already_owned = set((await self.session.execute(owned_stmt)).scalars().all())
        if already_owned:
            titles = ", ".join(c.title for c in ordered_courses if c.id in already_owned)
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, f"You already have access to: {titles} - please remove from your cart"
            )

        subtotal_amount = sum(float(c.price) for c in ordered_courses)
        discount_amount = 0.0
        coupon_id = None
        amount = subtotal_amount

        if coupon_code:
            application = await self.coupon_service.validate_and_compute(coupon_code, user, ordered_courses)
            coupon_id = application.coupon.id
            discount_amount = application.discount_amount
            amount = application.total_amount

        tax_rate, tax_amount, amount = self._compute_tax(amount)

        reference = self._generate_reference()
        gateway = self._get_gateway(gateway_type)

        metadata = {
            "user_id": str(user.id),
            "transaction_type": TransactionTypeEnum.CART_PURCHASE.value,
            "course_ids": [str(c.id) for c in ordered_courses],
            "save_card": save_card,
            "coupon_code": coupon_code,
        }

        gateway_response = await gateway.initialize_transaction(
            amount=amount, email=user.email, reference=reference, metadata=metadata
        )

        transaction = Transaction(
            user_id=user.id,
            amount=amount,
            subtotal_amount=subtotal_amount,
            discount_amount=discount_amount,
            tax_rate=tax_rate,
            tax_amount=tax_amount,
            coupon_id=coupon_id,
            reference=reference,
            gateway=gateway_type,
            status=TransactionStatusEnum.PENDING,
            transaction_type=TransactionTypeEnum.CART_PURCHASE,
            related_id=None,
        )
        self.session.add(transaction)
        await self.session.flush()

        await self.repo.add_transaction_items(transaction.id, [(c.id, float(c.price)) for c in ordered_courses])

        await self.session.commit()
        return gateway_response

    async def charge_saved_card(self, payload: ChargeSavedCardRequest, user: User) -> dict:
        card = await self.repo.get_saved_card_by_id(payload.card_id)
        if not card or card.user_id != user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Saved card not found")

        amount = 0.0
        subtotal_amount: float | None = None
        # Validate amount and related_id
        if payload.transaction_type == TransactionTypeEnum.COURSE_PURCHASE:
            course = await self.course_repo.get_by_id(payload.related_id)
            if not course or course.price is None:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid course or course is free")
            self._ensure_open_for_enrolment(course)
            amount = float(course.price)
            subtotal_amount = amount
        elif payload.transaction_type == TransactionTypeEnum.SUBSCRIPTION:
            plan = await self.repo.get_plan_by_id(payload.related_id)
            if not plan:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid plan")
            amount = float(plan.price)
            subtotal_amount = amount

        tax_rate, tax_amount, amount = self._compute_tax(amount)

        reference = self._generate_reference()
        gateway = self._get_gateway(card.gateway)
        
        metadata = {
            "user_id": str(user.id),
            "transaction_type": payload.transaction_type.value,
            "related_id": str(payload.related_id) if payload.related_id else None,
            "save_card": False, # Card is already saved
        }

        # Create pending transaction
        transaction = Transaction(
            user_id=user.id,
            amount=amount,
            subtotal_amount=subtotal_amount,
            tax_rate=tax_rate,
            tax_amount=tax_amount,
            reference=reference,
            gateway=card.gateway,
            status=TransactionStatusEnum.PENDING,
            transaction_type=payload.transaction_type,
            related_id=payload.related_id,
        )
        self.session.add(transaction)
        await self.session.flush()

        # Charge via gateway
        try:
            charge_result = await gateway.charge_saved_card(
                authorization_code=card.authorization_code,
                amount=amount,
                email=user.email,
                reference=reference,
                metadata=metadata
            )
        except Exception as e:
            transaction.status = TransactionStatusEnum.FAILED
            await self.session.commit()
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))

        transaction.status = TransactionStatusEnum(charge_result["status"])
        transaction.gateway_response = charge_result.get("full_response")

        if transaction.status == TransactionStatusEnum.SUCCESS:
            await self._grant_access(transaction)

        await self.session.commit()
        return {"status": transaction.status.value, "reference": reference}

    async def verify_transaction(self, reference: str) -> Transaction:
        transaction = await self.repo.get_transaction_by_reference(reference, for_update=True)
        if not transaction:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Transaction not found")

        if transaction.status != TransactionStatusEnum.PENDING:
            return transaction # Already processed

        gateway = self._get_gateway(transaction.gateway)
        verify_result = await gateway.verify_transaction(reference)

        transaction.status = TransactionStatusEnum(verify_result["status"])
        transaction.gateway_response = verify_result.get("full_response")

        if transaction.status == TransactionStatusEnum.SUCCESS:
            # Grant access
            await self._grant_access(transaction)

            # Save card if requested and auth data exists
            metadata = transaction.gateway_response.get("metadata", {}) if transaction.gateway_response else {}
            auth_data = verify_result.get("authorization")
            
            save_card_val = metadata.get("save_card")
            should_save = False
            if isinstance(save_card_val, str):
                should_save = save_card_val.lower() in ("true", "1", "yes")
            else:
                should_save = bool(save_card_val)
            
            if should_save and auth_data and auth_data.get("reusable"):
                await self._save_card(transaction.user_id, transaction.gateway, auth_data)

        await self.session.commit()
        return transaction

    async def _grant_course_access(self, user_id: uuid.UUID, course_id: uuid.UUID) -> None:
        from app.modules.learning.entity import UserCourseProgress
        from sqlalchemy import select

        access = UserCourseAccess(
            user_id=user_id, course_id=course_id, granted_via=CourseAccessGrantedViaEnum.PURCHASE
        )
        self.session.add(access)

        stmt = select(UserCourseProgress).where(
            UserCourseProgress.user_id == user_id, UserCourseProgress.course_id == course_id
        )
        existing_progress = (await self.session.execute(stmt)).scalar_one_or_none()
        if not existing_progress:
            self.session.add(UserCourseProgress(user_id=user_id, course_id=course_id))

    async def _redeem_coupon_if_used(self, transaction: Transaction) -> None:
        if not transaction.coupon_id:
            return
        coupon = await self.coupon_service.repo.get_by_id(transaction.coupon_id)
        if coupon:
            await self.coupon_service.redeem(
                coupon, transaction.user_id, transaction.id, float(transaction.discount_amount or 0)
            )

    async def _grant_access(self, transaction: Transaction):
        if transaction.transaction_type == TransactionTypeEnum.COURSE_PURCHASE:
            await self._grant_course_access(transaction.user_id, transaction.related_id)
            await self._redeem_coupon_if_used(transaction)

            course = await self.course_repo.get_by_id(transaction.related_id)
            await self.activity_service.log_activity(
                transaction.user_id,
                ActivityTypeEnum.PAYMENT_SUCCESSFUL,
                {"transaction_type": "COURSE_PURCHASE", "course_id": str(transaction.related_id), "course_title": course.title if course else "Unknown", "amount": float(transaction.amount)}
            )

            if course:
                await self._send_payment_receipt(transaction, [course])
                await self._notify_payment_success(transaction, course.title if course else "your course")

        elif transaction.transaction_type == TransactionTypeEnum.CART_PURCHASE:
            from app.modules.cart.repository import CartRepository

            items = await self.repo.get_transaction_items(transaction.id)
            course_ids = [item.course_id for item in items]
            courses_by_id = {c.id: c for c in await self.course_repo.get_many_by_ids(course_ids)}

            for course_id in course_ids:
                await self._grant_course_access(transaction.user_id, course_id)

            await self._redeem_coupon_if_used(transaction)

            purchased_courses = [courses_by_id[cid] for cid in course_ids if cid in courses_by_id]
            await self.activity_service.log_activity(
                transaction.user_id,
                ActivityTypeEnum.PAYMENT_SUCCESSFUL,
                {
                    "transaction_type": "CART_PURCHASE",
                    "course_ids": [str(cid) for cid in course_ids],
                    "course_titles": [c.title for c in purchased_courses],
                    "amount": float(transaction.amount),
                },
            )

            await CartRepository(self.session).clear(transaction.user_id)

            if purchased_courses:
                await self._send_payment_receipt(transaction, purchased_courses)
                await self._notify_payment_success(transaction, self._items_summary(purchased_courses))

        elif transaction.transaction_type == TransactionTypeEnum.SUBSCRIPTION:
            plan = await self.repo.get_plan_by_id(transaction.related_id)
            if plan:
                now = datetime.now(timezone.utc)
                end_date = now + timedelta(days=plan.duration_days)
                subscription = UserSubscription(
                    user_id=transaction.user_id,
                    plan_id=plan.id,
                    start_date=now,
                    end_date=end_date,
                    is_active=True
                )
                self.session.add(subscription)
                
                await self.activity_service.log_activity(
                    transaction.user_id,
                    ActivityTypeEnum.PAYMENT_SUCCESSFUL,
                    {"transaction_type": "SUBSCRIPTION", "plan_id": str(plan.id), "plan_name": plan.name, "amount": float(transaction.amount)}
                )
                await self._notify_payment_success(transaction, f"the {plan.name} subscription")

    async def _build_receipt_pdf(self, transaction: Transaction, user: User, courses: list) -> bytes:
        coupon_code = None
        if transaction.coupon_id:
            coupon = await self.coupon_service.repo.get_by_id(transaction.coupon_id)
            coupon_code = coupon.code if coupon else None
        return render_payment_receipt_pdf(
            recipient_name=f"{user.first_name} {user.last_name}",
            recipient_email=user.email,
            items=[{"title": c.title, "unit_price": float(c.price)} for c in courses],
            subtotal_amount=float(transaction.subtotal_amount) if transaction.subtotal_amount is not None else float(transaction.amount),
            discount_amount=float(transaction.discount_amount or 0),
            total_amount=float(transaction.amount),
            coupon_code=coupon_code,
            reference=transaction.reference,
            payment_date_str=transaction.created_at.strftime("%B %d, %Y"),
            payment_method=transaction.gateway.value.title(),
            tax_rate=float(transaction.tax_rate or 0),
            tax_amount=float(transaction.tax_amount or 0),
        )

    def _items_summary(self, courses: list) -> str:
        if len(courses) == 1:
            return courses[0].title
        titles = ", ".join(c.title for c in courses)
        return f"{len(courses)} courses ({titles})"

    async def get_course_receipt_pdf(self, reference: str, current_user: User) -> tuple[bytes, str]:
        transaction = await self.repo.get_transaction_by_reference(reference)
        if not transaction:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Transaction not found")
        if transaction.user_id != current_user.id and current_user.user_type != UserTypeEnum.ADMIN:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You do not have access to this receipt")
        if transaction.transaction_type not in (TransactionTypeEnum.COURSE_PURCHASE, TransactionTypeEnum.CART_PURCHASE):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Receipts are only available for course purchases")
        if transaction.status != TransactionStatusEnum.SUCCESS:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Receipt is only available for successful payments")

        if transaction.transaction_type == TransactionTypeEnum.COURSE_PURCHASE:
            course = await self.course_repo.get_by_id(transaction.related_id)
            if not course:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Course not found")
            courses = [course]
        else:
            items = await self.repo.get_transaction_items(transaction.id)
            courses_by_id = {c.id: c for c in await self.course_repo.get_many_by_ids([i.course_id for i in items])}
            courses = [courses_by_id[i.course_id] for i in items if i.course_id in courses_by_id]
            if not courses:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Course not found")

        user = await self.session.get(User, transaction.user_id)
        if not user:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")

        pdf_bytes = await self._build_receipt_pdf(transaction, user, courses)
        return pdf_bytes, f"Receipt-{transaction.reference}.pdf"

    async def get_my_transaction_detail(self, reference: str, current_user: User) -> dict:
        """One of the current user's orders with its courses or plan, coupon and payment facts."""
        transaction = await self.repo.get_transaction_by_reference(reference)
        # Someone else's order answers like a missing one, so references can't be probed.
        if not transaction or transaction.user_id != current_user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")

        plan = None
        if transaction.transaction_type == TransactionTypeEnum.CART_PURCHASE:
            lines = await self.repo.get_transaction_items(transaction.id)
            courses = {c.id: c for c in await self.course_repo.get_many_by_ids([i.course_id for i in lines])}
            pairs = [(courses.get(line.course_id), line.course_id, float(line.unit_price)) for line in lines]
        elif transaction.transaction_type == TransactionTypeEnum.COURSE_PURCHASE and transaction.related_id:
            course = await self.course_repo.get_by_id(transaction.related_id)
            price = transaction.subtotal_amount if transaction.subtotal_amount is not None else transaction.amount
            pairs = [(course, transaction.related_id, float(price))]
        else:
            pairs = []
            if transaction.related_id:
                plan = await self.session.get(SubscriptionPlan, transaction.related_id)

        instructor_ids = {c.instructor_id for c, _, _ in pairs if c is not None and c.instructor_id}
        instructors: dict = {}
        if instructor_ids:
            rows = (await self.session.execute(select(User).where(User.id.in_(instructor_ids)))).scalars().all()
            instructors = {u.id: f"{u.first_name} {u.last_name}".strip() for u in rows}

        items = [
            {
                "course_id": course_id,
                "title": course.title if course else "Course no longer available",
                "slug": course.slug if course else None,
                "thumbnail_url": course.thumbnail_url if course else None,
                "instructor_name": instructors.get(course.instructor_id) if course else None,
                "unit_price": unit_price,
            }
            for course, course_id, unit_price in pairs
        ]

        coupon_code = None
        if transaction.coupon_id:
            coupon = await self.session.get(Coupon, transaction.coupon_id)
            coupon_code = coupon.code if coupon else None

        is_course = transaction.transaction_type in (
            TransactionTypeEnum.COURSE_PURCHASE,
            TransactionTypeEnum.CART_PURCHASE,
        )
        return {
            "id": transaction.id,
            "reference": transaction.reference,
            "amount": float(transaction.amount),
            "subtotal_amount": float(transaction.subtotal_amount) if transaction.subtotal_amount is not None else None,
            "discount_amount": float(transaction.discount_amount or 0),
            "tax_rate": float(transaction.tax_rate or 0),
            "tax_amount": float(transaction.tax_amount or 0),
            "gateway": transaction.gateway,
            "status": transaction.status,
            "transaction_type": transaction.transaction_type,
            "created_at": transaction.created_at,
            "updated_at": transaction.updated_at,
            "coupon_code": coupon_code,
            "items": items,
            "plan": (
                {
                    "id": plan.id,
                    "name": plan.name,
                    "description": plan.description,
                    "duration_days": plan.duration_days,
                    "price": float(plan.price),
                }
                if plan
                else None
            ),
            "payment": payment_summary(transaction.gateway_response),
            "customer_name": f"{current_user.first_name} {current_user.last_name}".strip(),
            "customer_email": current_user.email,
            "receipt_available": is_course and transaction.status == TransactionStatusEnum.SUCCESS,
        }

    async def _send_payment_receipt(self, transaction: Transaction, courses: list) -> None:
        try:
            user = await self.session.get(User, transaction.user_id)
            if not user:
                return

            payment_date = transaction.created_at.strftime("%B %d, %Y")
            amount = float(transaction.amount)

            receipt_pdf = await self._build_receipt_pdf(transaction, user, courses)

            frontend_url = settings.frontend_url.rstrip("/")
            dashboard_link = f"{frontend_url}/dashboard"
            course_links = [
                (course.title, f"{frontend_url}/dashboard/course-catalogue/{course.slug}") for course in courses
            ]

            await email_service.send_course_payment_receipt_email(
                to_email=user.email,
                first_name=user.first_name,
                items_summary=self._items_summary(courses),
                amount=amount,
                reference=transaction.reference,
                payment_date=payment_date,
                receipt_pdf=receipt_pdf,
                dashboard_link=dashboard_link,
                course_links=course_links,
            )
        except Exception as e:
            logger.error(f"Failed to send payment receipt for transaction {transaction.reference}: {e}")

    async def _notify_payment_success(self, transaction: Transaction, items_summary: str) -> None:
        try:
            user = await self.session.get(User, transaction.user_id)
            if not user:
                return
            notifications = NotificationService(self.session)
            await notifications.notify_payment_successful(
                user, float(transaction.amount), transaction.reference, items_summary
            )
            await notifications.notify_admins_new_payment(user, float(transaction.amount), transaction.reference)
        except Exception as e:
            logger.error(f"Failed to create payment notifications for transaction {transaction.reference}: {e}")

    async def _save_card(self, user_id: uuid.UUID, gateway: PaymentGatewayEnum, auth_data: dict):
        signature = auth_data.get("signature")
        if signature:
            from sqlalchemy import select
            stmt = select(SavedCard).where(SavedCard.signature == signature, SavedCard.user_id == user_id)
            existing = (await self.session.execute(stmt)).scalar_one_or_none()
            if existing:
                return existing

        existing_cards = await self.repo.list_user_saved_cards(user_id)

        card = SavedCard(
            user_id=user_id,
            gateway=gateway,
            authorization_code=auth_data["authorization_code"],
            last4=str(auth_data.get("last4", "XXXX")),
            exp_month=str(auth_data.get("exp_month", "XX")),
            exp_year=str(auth_data.get("exp_year", "XXXX")),
            card_type=str(auth_data.get("card_type", "unknown")),
            bank=str(auth_data.get("bank", "")) if auth_data.get("bank") else None,
            signature=signature,
            is_default=len(existing_cards) == 0,
        )
        self.session.add(card)
        return card

    async def delete_saved_card(self, card_id: uuid.UUID, user: User) -> None:
        card = await self.repo.get_saved_card_by_id(card_id)
        if not card or card.user_id != user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Saved card not found")

        was_default = card.is_default
        card.mark_deleted(user.id)
        await self.session.flush()

        if was_default:
            remaining = await self.repo.list_user_saved_cards(user.id)
            if remaining:
                remaining[0].is_default = True

        await self.session.commit()

    async def set_default_card(self, card_id: uuid.UUID, user: User) -> SavedCard:
        card = await self.repo.get_saved_card_by_id(card_id)
        if not card or card.user_id != user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Saved card not found")

        await self.repo.unset_default_cards(user.id)
        card.is_default = True
        await self.session.commit()
        return card

    async def get_tax_report(self, filters, pagination) -> dict:
        transactions, total, total_tax_amount = await self.repo.get_tax_report(filters, pagination)
        return {
            "transactions": transactions,
            "total": total,
            "total_tax_amount": total_tax_amount,
        }

    async def get_current_subscription(self, user_id: uuid.UUID) -> UserSubscription | None:
        from sqlalchemy import select
        now = datetime.now(timezone.utc)
        stmt = select(UserSubscription).where(
            UserSubscription.user_id == user_id,
            UserSubscription.is_active.is_(True),
            UserSubscription.end_date > now
        ).order_by(UserSubscription.end_date.desc())
        
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def cancel_subscription(self, user_id: uuid.UUID) -> dict:
        sub = await self.get_current_subscription(user_id)
        if not sub:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No active subscription found")
        
        sub.auto_renew = False
        await self.session.commit()
        return {"message": "Subscription cancelled. You will continue to have access until your billing cycle ends."}

    async def change_subscription_plan(self, user_id: uuid.UUID, new_plan_id: uuid.UUID) -> dict:
        sub = await self.get_current_subscription(user_id)
        if not sub:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No active subscription found to upgrade/downgrade")
            
        plan = await self.repo.get_plan_by_id(new_plan_id)
        if not plan or not plan.is_active:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The requested plan does not exist or is inactive")
            
        if sub.plan_id == new_plan_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "You are already subscribed to this plan")

        sub.pending_plan_id = new_plan_id
        sub.auto_renew = True # Ensure auto-renew is on so the new plan gets charged
        await self.session.commit()
        return {"message": f"Your plan will change to {plan.name} at the end of your current billing cycle."}

    async def process_daily_subscriptions(self) -> dict:
        import logging
        logger = logging.getLogger(__name__)
        notifications = NotificationService(self.session)

        # 1. Notify users whose subscriptions are expiring in 2 days
        expiring_in_2_days = await self.repo.get_subscriptions_expiring_in_days(2)
        for subscription, plan, user in expiring_in_2_days:
            if not subscription.auto_renew:
                continue
            try:
                await email_service.send_subscription_expiring_soon_email(
                    to_email=user.email,
                    first_name=user.first_name,
                    plan_name=plan.name,
                    updated_price=float(plan.price),
                    expiry_date=subscription.end_date.strftime("%Y-%m-%d"),
                )
                await notifications.notify_subscription_expiring_soon(
                    user, plan.name, subscription.end_date.strftime("%Y-%m-%d")
                )
            except Exception as e:
                logger.error(f"Failed to send expiring email to {user.email}: {e}")

        # 2. Process renewals for subscriptions expiring today or past due
        expiring_today = await self.repo.get_subscriptions_expiring_today_or_past_due()
        renewed_count = 0
        failed_count = 0
        expired_count = 0

        for subscription, plan, user in expiring_today:
            # Check for auto-renew
            if not subscription.auto_renew:
                subscription.is_active = False
                await email_service.send_subscription_expired_email(
                    to_email=user.email,
                    first_name=user.first_name,
                    plan_name=plan.name,
                )
                await notifications.notify_subscription_expired(user, plan.name)
                expired_count += 1
                await self.session.commit()
                continue
                
            # Handle plan change if pending
            current_plan = plan
            if subscription.pending_plan_id:
                new_plan = await self.repo.get_plan_by_id(subscription.pending_plan_id)
                if new_plan and new_plan.is_active:
                    current_plan = new_plan
                    subscription.plan_id = new_plan.id
                subscription.pending_plan_id = None
                
            # Check for saved card
            saved_card = await self.repo.get_default_saved_card(user.id)
            if saved_card:
                # Try to charge
                subtotal_amount = float(current_plan.price)
                tax_rate, tax_amount, amount = self._compute_tax(subtotal_amount)
                reference = self._generate_reference()
                gateway = self._get_gateway(saved_card.gateway)

                metadata = {
                    "user_id": str(user.id),
                    "transaction_type": TransactionTypeEnum.SUBSCRIPTION.value,
                    "related_id": str(current_plan.id),
                    "save_card": False,
                }

                transaction = Transaction(
                    user_id=user.id,
                    amount=amount,
                    subtotal_amount=subtotal_amount,
                    tax_rate=tax_rate,
                    tax_amount=tax_amount,
                    reference=reference,
                    gateway=saved_card.gateway,
                    status=TransactionStatusEnum.PENDING,
                    transaction_type=TransactionTypeEnum.SUBSCRIPTION,
                    related_id=current_plan.id,
                )
                self.session.add(transaction)
                await self.session.flush()

                try:
                    charge_result = await gateway.charge_saved_card(
                        authorization_code=saved_card.authorization_code,
                        amount=amount,
                        email=user.email,
                        reference=reference,
                        metadata=metadata
                    )
                    transaction.status = TransactionStatusEnum(charge_result["status"])
                    transaction.gateway_response = charge_result.get("full_response")

                    if transaction.status == TransactionStatusEnum.SUCCESS:
                        # Success
                        now = datetime.now(timezone.utc)
                        subscription.end_date = now + timedelta(days=current_plan.duration_days)
                        await email_service.send_subscription_renewed_email(
                            to_email=user.email,
                            first_name=user.first_name,
                            plan_name=current_plan.name,
                            amount=amount,
                            next_expiry_date=subscription.end_date.strftime("%Y-%m-%d"),
                        )
                        await notifications.notify_subscription_renewed(user, current_plan.name)
                        renewed_count += 1
                    else:
                        # Failed charge
                        subscription.is_active = False
                        await email_service.send_subscription_renewal_failed_email(
                            to_email=user.email,
                            first_name=user.first_name,
                            plan_name=current_plan.name,
                        )
                        await notifications.notify_subscription_renewal_failed(user, current_plan.name)
                        failed_count += 1
                except Exception as e:
                    logger.error(f"Charge failed for user {user.email}: {e}")
                    transaction.status = TransactionStatusEnum.FAILED
                    subscription.is_active = False
                    await email_service.send_subscription_renewal_failed_email(
                        to_email=user.email,
                        first_name=user.first_name,
                        plan_name=current_plan.name,
                    )
                    await notifications.notify_subscription_renewal_failed(user, current_plan.name)
                    failed_count += 1
            else:
                # No saved card
                subscription.is_active = False
                await email_service.send_subscription_expired_email(
                    to_email=user.email,
                    first_name=user.first_name,
                    plan_name=current_plan.name,
                )
                await notifications.notify_subscription_expired(user, current_plan.name)
                expired_count += 1

            await self.session.commit()

        return {
            "notified_2_days": len(expiring_in_2_days),
            "renewed": renewed_count,
            "failed_renewal": failed_count,
            "expired_no_card": expired_count
        }


def payment_summary(gateway_response: dict | None) -> dict | None:
    """Pick the display-safe parts of a gateway's response: how it was paid and when.

    Authorization codes, signatures, customer codes and the like are left out on purpose.
    """
    if not isinstance(gateway_response, dict):
        return None
    auth = gateway_response.get("authorization")
    if not isinstance(auth, dict):
        auth = {}

    def text(value) -> str | None:
        value = str(value).strip() if value is not None else ""
        return value or None

    last4 = text(auth.get("last4"))
    if last4 and not re.fullmatch(r"\d{4}", last4):
        last4 = None

    paid_at = None
    raw_paid = gateway_response.get("paid_at") or gateway_response.get("paidAt") or gateway_response.get("transaction_date")
    if raw_paid:
        try:
            paid_at = datetime.fromisoformat(str(raw_paid).replace("Z", "+00:00"))
        except ValueError:
            paid_at = None

    summary = {
        "channel": text(gateway_response.get("channel") or auth.get("channel")),
        "card_type": text(auth.get("card_type")),
        "brand": text(auth.get("brand")),
        "last4": last4,
        "exp_month": text(auth.get("exp_month")),
        "exp_year": text(auth.get("exp_year")),
        "bank": text(auth.get("bank")),
        "currency": text(gateway_response.get("currency")),
        "paid_at": paid_at,
        "gateway_message": text(gateway_response.get("gateway_response")),
    }
    return summary if any(summary.values()) else None

import enum
import logging
import uuid
from datetime import datetime, timezone
from typing import Sequence

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.pagination import PaginationParams
from app.modules.course.entity import Course
from app.modules.course.repository import CourseRepository
from app.modules.governance.audit_service import AuditEntityTypeEnum, AuditService
from app.modules.governance.dto import (
    StaffMemberDTO,
    StaffMemberRolesDTO,
    StaffRoleAssignmentReadDTO,
    StaffRoleCourseRefDTO,
    StaffRoleGrantDTO,
    StaffRoleGrantViewDTO,
)
from app.modules.governance.entity import StaffRoleAssignment
from app.modules.governance.permission_service import PermissionService
from app.modules.governance.permissions import PermissionEnum, StaffRoleEnum
from app.modules.governance.presenter import UserDirectory
from app.modules.notification.entity import NotificationTypeEnum
from app.modules.notification.service import NotificationService
from app.modules.user.entity import User
from app.modules.user.repository import UserRepository

logger = logging.getLogger(__name__)


class StaffRoleStatusEnum(str, enum.Enum):
    ACTIVE = "ACTIVE"
    REVOKED = "REVOKED"
    ALL = "ALL"


class StaffRoleService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.permissions = PermissionService(session)
        self.audit = AuditService(session)

    async def grant(self, payload: StaffRoleGrantDTO, actor: User) -> StaffRoleAssignment:
        granted, _ = await self.grant_many(
            payload.user_id,
            [payload.role],
            [payload.course_id] if payload.course_id else [],
            payload.reason,
            payload.expires_at,
            actor,
        )
        return granted[0]

    async def grant_many(
        self,
        user_id: uuid.UUID,
        roles: Sequence[StaffRoleEnum],
        course_ids: Sequence[uuid.UUID],
        reason: str | None,
        expires_at: datetime | None,
        actor: User,
    ) -> tuple[list[StaffRoleAssignment], list[StaffRoleAssignment]]:
        """Grant every role in every scope (the listed courses, or the platform when
        none are given) in one transaction. Returns (granted, already held); 409 when
        there was nothing new to grant."""
        await self.permissions.ensure(actor, PermissionEnum.MANAGE_STAFF_ROLES)
        roles = list(dict.fromkeys(roles))
        scopes: list[uuid.UUID | None] = list(dict.fromkeys(course_ids)) or [None]
        now = datetime.now(timezone.utc)

        user = await UserRepository(self.session).get_by_id(user_id)
        if user is None or not user.is_active:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
        for course_id in scopes:
            if course_id is not None and await CourseRepository(self.session).get_by_id(course_id) is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Course not found")
        if expires_at is not None and expires_at <= now:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "expires_at must be in the future")

        rows = (
            await self.session.execute(
                select(StaffRoleAssignment).where(
                    StaffRoleAssignment.user_id == user_id,
                    StaffRoleAssignment.role.in_(roles),
                    StaffRoleAssignment.revoked_at.is_(None),
                    StaffRoleAssignment.deleted_at.is_(None),
                )
            )
        ).scalars().all()
        existing = {(r.role, r.course_id): r for r in rows}

        held: list[StaffRoleAssignment] = []
        wanted: list[tuple[StaffRoleEnum, uuid.UUID | None]] = []
        for course_id in scopes:
            for role in roles:
                current = existing.get((role, course_id))
                if current is not None and (current.expires_at is None or current.expires_at > now):
                    held.append(current)
                    continue
                if current is not None:
                    # Lapsed but never revoked: close it, so the role can be given again.
                    current.revoked_at = now
                    current.revoked_by = actor.id
                    current.revoke_reason = "Expired"
                    current.updated_by = actor.id
                wanted.append((role, course_id))
        if not wanted:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This user already holds that role for that scope"
                if len(held) == 1
                else "This user already holds all of those roles there",
            )

        actor_permissions = await self.permissions.permissions(actor)
        granted = [
            StaffRoleAssignment(
                user_id=user_id,
                role=role,
                course_id=course_id,
                granted_by=actor.id,
                reason=reason,
                expires_at=expires_at,
                created_by=actor.id,
            )
            for role, course_id in wanted
        ]
        try:
            await self.session.flush()  # close lapsed rows before the unique index sees the new ones
            self.session.add_all(granted)
            await self.session.flush()
        except IntegrityError:
            await self.session.rollback()
            raise HTTPException(
                status.HTTP_409_CONFLICT, "Someone else just changed this person's roles. Refresh and try again."
            )
        for assignment in granted:
            self.audit.record(
                actor_id=actor.id,
                action="STAFF_ROLE_GRANTED",
                entity_type=AuditEntityTypeEnum.STAFF_ROLE,
                entity_id=assignment.id,
                course_id=assignment.course_id,
                comment=reason,
                actor_permissions=actor_permissions,
                metadata={"user_id": str(user_id), "role": assignment.role.value},
            )
        await self.session.commit()
        for assignment in granted:
            await self.session.refresh(assignment)

        names = _join(dict.fromkeys(_label(a.role.value) for a in granted))
        await self._notify(
            user,
            f"You were given the {names} role{'s' if len({a.role for a in granted}) > 1 else ''}",
            [a.course_id for a in granted],
        )
        return granted, held

    async def revoke(self, assignment_id: uuid.UUID, reason: str | None, actor: User) -> StaffRoleAssignment:
        return (await self.revoke_many([assignment_id], reason, actor))[0]

    async def revoke_many(
        self, assignment_ids: Sequence[uuid.UUID], reason: str | None, actor: User
    ) -> list[StaffRoleAssignment]:
        """Revoke every listed grant in one transaction, or none of them."""
        await self.permissions.ensure(actor, PermissionEnum.MANAGE_STAFF_ROLES)
        ids = list(dict.fromkeys(assignment_ids))
        rows = {
            r.id: r
            for r in (
                await self.session.execute(
                    select(StaffRoleAssignment).where(
                        StaffRoleAssignment.id.in_(ids), StaffRoleAssignment.deleted_at.is_(None)
                    )
                )
            ).scalars()
        }
        if len(rows) != len(ids):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Role assignment not found")
        if any(r.revoked_at is not None for r in rows.values()):
            raise HTTPException(status.HTTP_409_CONFLICT, "Role assignment is already revoked")

        assignments = [rows[i] for i in ids]
        now = datetime.now(timezone.utc)
        actor_permissions = await self.permissions.permissions(actor)
        for assignment in assignments:
            assignment.revoked_at = now
            assignment.revoked_by = actor.id
            assignment.revoke_reason = reason
            assignment.updated_by = actor.id
            self.audit.record(
                actor_id=actor.id,
                action="STAFF_ROLE_REVOKED",
                entity_type=AuditEntityTypeEnum.STAFF_ROLE,
                entity_id=assignment.id,
                course_id=assignment.course_id,
                comment=reason,
                actor_permissions=actor_permissions,
                metadata={"user_id": str(assignment.user_id), "role": assignment.role.value},
            )
        await self.session.commit()
        for assignment in assignments:
            await self.session.refresh(assignment)

        by_user: dict[uuid.UUID, list[StaffRoleAssignment]] = {}
        for assignment in assignments:
            by_user.setdefault(assignment.user_id, []).append(assignment)
        for user_id, removed in by_user.items():
            user = await UserRepository(self.session).get_by_id(user_id)
            if user is None:
                continue
            names = _join(dict.fromkeys(_label(a.role.value) for a in removed))
            many = len({a.role for a in removed}) > 1
            await self._notify(
                user,
                f"Your {names} role{'s were' if many else ' was'} removed",
                [a.course_id for a in removed],
            )
        return assignments

    # -- read models for the admin UI ------------------------------------------------

    async def present(self, rows: Sequence[StaffRoleAssignment]) -> list[StaffRoleGrantViewDTO]:
        """Attach user and course names to grants, batch-loading both (no N+1)."""
        users = UserDirectory(self.session)
        await users.load([r.user_id for r in rows] + [r.granted_by for r in rows])
        course_ids = {r.course_id for r in rows if r.course_id is not None}
        courses: dict[uuid.UUID, str] = {}
        if course_ids:
            result = await self.session.execute(select(Course.id, Course.title).where(Course.id.in_(course_ids)))
            courses = {row.id: row.title for row in result}
        return [
            StaffRoleGrantViewDTO(
                **StaffRoleAssignmentReadDTO.model_validate(r).model_dump(),
                user=users.get(r.user_id),
                course=StaffRoleCourseRefDTO(id=r.course_id, title=courses[r.course_id])
                if r.course_id in courses
                else None,
                granted_by_user=users.get(r.granted_by),
            )
            for r in rows
        ]

    async def list_members(
        self,
        pagination: PaginationParams,
        search: str | None = None,
        role: StaffRoleEnum | None = None,
        course_id: uuid.UUID | None = None,
        status: StaffRoleStatusEnum = StaffRoleStatusEnum.ACTIVE,
    ) -> tuple[list[StaffMemberRolesDTO], int]:
        """Grants grouped by person, so each staff member appears once with all of
        their roles. Filters narrow both which people match and which grants show;
        pagination is over people, not grants."""
        grant_filters = [StaffRoleAssignment.deleted_at.is_(None)]
        if status == StaffRoleStatusEnum.ACTIVE:
            grant_filters.append(StaffRoleAssignment.revoked_at.is_(None))
        elif status == StaffRoleStatusEnum.REVOKED:
            grant_filters.append(StaffRoleAssignment.revoked_at.is_not(None))
        if role is not None:
            grant_filters.append(StaffRoleAssignment.role == role)
        if course_id is not None:
            grant_filters.append(StaffRoleAssignment.course_id == course_id)

        holders = select(StaffRoleAssignment.user_id).where(*grant_filters).distinct()
        people = select(User).where(User.id.in_(holders), User.deleted_at.is_(None))
        if search and search.strip():
            term = f"%{search.strip()}%"
            people = people.where(
                or_(
                    User.first_name.ilike(term),
                    User.last_name.ilike(term),
                    (User.first_name + " " + User.last_name).ilike(term),
                    User.email.ilike(term),
                    User.username.ilike(term),
                )
            )

        total = (await self.session.execute(select(func.count()).select_from(people.subquery()))).scalar_one()
        page_users = (
            (
                await self.session.execute(
                    people.order_by(User.first_name, User.last_name, User.id)
                    .offset(pagination.offset)
                    .limit(pagination.limit)
                )
            )
            .scalars()
            .all()
        )
        if not page_users:
            return [], total

        grants = (
            (
                await self.session.execute(
                    select(StaffRoleAssignment).where(
                        *grant_filters, StaffRoleAssignment.user_id.in_([u.id for u in page_users])
                    )
                )
            )
            .scalars()
            .all()
        )
        views = await self.present(grants)
        by_user: dict[uuid.UUID, list[StaffRoleGrantViewDTO]] = {}
        for view in views:
            by_user.setdefault(view.user_id, []).append(view)

        now = datetime.now(timezone.utc)
        members: list[StaffMemberRolesDTO] = []
        for user in page_users:
            roles = by_user.get(user.id, [])
            # Active first, then platform-wide before course grants, then by course title.
            roles.sort(
                key=lambda g: (
                    g.revoked_at is not None,
                    g.course_id is not None,
                    (g.course.title.lower() if g.course else ""),
                    g.role.value,
                )
            )
            active = [g for g in roles if g.revoked_at is None and (g.expires_at is None or g.expires_at > now)]
            members.append(
                StaffMemberRolesDTO(
                    user=StaffMemberDTO(
                        id=user.id,
                        name=f"{user.first_name} {user.last_name}".strip(),
                        email=user.email,
                        username=user.username,
                        user_type=user.user_type.value,
                        profile_picture_url=user.profile_picture_url,
                    ),
                    roles=roles,
                    active_role_count=len(active),
                    platform_role_count=sum(1 for g in active if g.course_id is None),
                    course_count=len({g.course_id for g in active if g.course_id is not None}),
                )
            )
        return members, total

    async def _notify(self, user: User, title: str, course_ids: Sequence[uuid.UUID | None]) -> None:
        courses = {c for c in course_ids if c is not None}
        if not courses:
            scope = "across the platform"
        else:
            scope = "for one course" if len(courses) == 1 else f"for {len(courses)} courses"
        try:
            await NotificationService(self.session).notify_many(
                [user.id], NotificationTypeEnum.ROLE_CHANGED, title,
                f"This applies {scope}.", "/dashboard/approval-centre",
                {"course_id": str(next(iter(courses))) if len(courses) == 1 else None},
            )
        except Exception as exc:  # a notification failure must never undo the grant
            logger.warning("Failed to notify user %s of a role change: %s", user.id, exc)


def _label(value: str) -> str:
    return value.replace("_", " ").title().replace("Qa ", "QA ")


def _join(names) -> str:
    """"A", "A and B", "A, B and C"."""
    names = list(names)
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"

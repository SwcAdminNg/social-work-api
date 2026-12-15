"""Admin-controlled approval workflow settings (currently one switch).

`content_governance_enabled` in the environment decides whether the workflow runs
at all. This decides how strict it is: whether the separation-of-duties rules apply,
or one person holding the right roles may sign off every stage.
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.modules.governance.audit_service import AuditEntityTypeEnum, AuditService
from app.modules.governance.dto import GovernanceSettingsDTO, GovernanceSettingsUpdateDTO
from app.modules.governance.entity import GOVERNANCE_SETTINGS_ID, GovernanceSettings, StaffRoleAssignment
from app.modules.governance.permission_service import PermissionService
from app.modules.governance.permissions import PermissionEnum, permissions_for_roles
from app.modules.governance.presenter import UserDirectory
from app.modules.governance.workflow import STAGE_PERMISSIONS
from app.modules.user.entity import User


class GovernanceSettingsService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.permissions = PermissionService(session)

    async def read(self) -> GovernanceSettingsDTO:
        row = await self.session.get(GovernanceSettings, GOVERNANCE_SETTINGS_ID)
        people = await self._full_approver_ids()
        users = UserDirectory(self.session)
        await users.load([*people, row.updated_by if row else None])
        return GovernanceSettingsDTO(
            governance_enabled=settings.content_governance_enabled,
            allow_single_approver=bool(row and row.allow_single_approver),
            updated_at=row.updated_at if row else None,
            updated_by=users.get(row.updated_by) if row else None,
            full_approvers=sorted(
                (u for u in (users.get(i) for i in people) if u is not None), key=lambda u: u.name.lower()
            ),
        )

    async def update(self, payload: GovernanceSettingsUpdateDTO, actor: User) -> GovernanceSettingsDTO:
        await self.permissions.ensure(actor, PermissionEnum.MANAGE_STAFF_ROLES)
        row = (
            await self.session.execute(
                select(GovernanceSettings).where(GovernanceSettings.id == GOVERNANCE_SETTINGS_ID).with_for_update()
            )
        ).scalar_one_or_none()
        if row is None:
            row = GovernanceSettings(id=GOVERNANCE_SETTINGS_ID, allow_single_approver=False, created_by=actor.id)
            self.session.add(row)
        before = row.allow_single_approver
        if before != payload.allow_single_approver:
            row.allow_single_approver = payload.allow_single_approver
            row.updated_by = actor.id
            AuditService(self.session).record(
                actor_id=actor.id,
                action="SINGLE_APPROVER_ENABLED" if payload.allow_single_approver else "SINGLE_APPROVER_DISABLED",
                entity_type=AuditEntityTypeEnum.GOVERNANCE_SETTINGS,
                entity_id=GOVERNANCE_SETTINGS_ID,
                from_status="ONE_PERSON" if before else "SEPARATE_PEOPLE",
                to_status="ONE_PERSON" if payload.allow_single_approver else "SEPARATE_PEOPLE",
                comment=(payload.reason or "").strip() or None,
                actor_permissions=await self.permissions.permissions(actor),
            )
        await self.session.commit()
        await self.session.refresh(row)
        return await self.read()

    async def _full_approver_ids(self) -> list[uuid.UUID]:
        """People whose platform-wide roles cover every review stage, i.e. who could
        take any course from submission to final approval on their own."""
        stmt = (
            select(StaffRoleAssignment.user_id, StaffRoleAssignment.role)
            .join(User, User.id == StaffRoleAssignment.user_id)
            .where(
                StaffRoleAssignment.course_id.is_(None),
                StaffRoleAssignment.revoked_at.is_(None),
                StaffRoleAssignment.deleted_at.is_(None),
                or_(
                    StaffRoleAssignment.expires_at.is_(None),
                    StaffRoleAssignment.expires_at > datetime.now(timezone.utc),
                ),
                User.is_active.is_(True),
                User.deleted_at.is_(None),
            )
        )
        roles: dict[uuid.UUID, set] = {}
        for user_id, role in (await self.session.execute(stmt)).all():
            roles.setdefault(user_id, set()).add(role)
        return [
            user_id
            for user_id, held in roles.items()
            if all(needed & permissions_for_roles(held) for needed in STAGE_PERMISSIONS.values())
        ]

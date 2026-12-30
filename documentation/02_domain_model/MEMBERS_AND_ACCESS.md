# Members and Access

## Purpose

This document describes organization membership, capabilities, teacher profiles, and Clerk synchronization.

## Intended Reader

This document targets backend and frontend engineers implementing access control.

## Prerequisites

Read [Security and Tenant Isolation](../08_security_quality/SECURITY_AND_TENANT_ISOLATION.md).

## What the System Does

Clerk provides identity and organization membership.
Cronos stores local membership state, capabilities, access mode, and teacher linkage.

## Why the Behavior Exists

Local state supports tenant queries, route guards, operational permissions, and recovery after provider synchronization failures.

## Components and Ownership

| Area | Implementation |
| :--- | :--- |
| Access models | `backend/app/models.py` |
| Auth dependencies | `backend/app/api/deps.py` |
| Member API | `backend/app/api/v1/endpoints/members.py` |
| Clerk webhook | `backend/app/api/v1/endpoints/webhooks.py`, `backend/app/services/member_webhook_service.py` |
| Clerk sync | `backend/app/services/clerk_sync.py`, `backend/app/services/member_reconciliation_service.py` |
| Access operations | `backend/app/services/member_access_operation_service.py` |
| Frontend guards | `frontend/src/routeGuards.jsx`, `frontend/src/roleAccess.js` |

## Data or Request Flow

1. Clerk identifies the signed-in user and active organization.
2. Cronos resolves the local membership inside that organization.
3. The API checks active lifecycle and access status.
4. Capability checks allow `admin` or `teacher` operations.
5. Webhooks and member actions reconcile provider and local state.

## Contracts and Invariants

- Active access requires `lifecycle_status=active` and `access_status=active`.
- Capabilities are `admin` and `teacher`.
- Clerk organization roles are `org:member` and `org:admin`.
- A teacher route requires a linked `teacher_id`.
- A member can hold both capabilities.
- The Foundation founder is the active administrator whose Clerk user id matches the Clerk organization's `created_by` value.
  `created_by_membership_id` records the local inviter and does not prove who created the Clerk organization.
  The backend reports `can_manage_foundation` only for the verified creator with active admin access while Foundation is incomplete.
  Other administrators receive `403` from the Foundation draft and completion endpoints, including after completion.
- Completed organizations return `can_manage_foundation=false` from `/members/me` without another Clerk organization lookup.
  The Foundation endpoint dependencies still verify the creator before serving draft or completion requests.
- `scheduler_only` teacher access does not imply platform login access.
- A `scheduler_only` teacher can exist without an account: the membership has no `account_id`, access stays `none`, and the teacher never reaches Clerk.
  No invitation, access operation, or reconciliation applies to that teacher.
  Every other member needs an account.
- The process number (`Teacher.process_number`) is optional text, unique per school, and keeps leading zeros.
  It identifies a teacher without an email in the CSV files.
  A duplicate gives `409 process_number_in_use`.
  A teacher without an email cannot lose the number (`422 process_number_required`).
- Giving platform access to a teacher without an account needs an email in the same update (`422 member_email_required`).
  The update links a pending account to the same membership and teacher, then sends the invitation through the access operation ledger.
  An email that already belongs to another member of the school gives `409 member_already_exists`.
  Adding an email without changing access links the account and sends nothing.
- The team screen (`Members.jsx`) lists the process number, shows "Sem acesso" for a teacher without access, and blocks saving until an email is given when the change grants access.
  It also blocks a member with neither an email nor a process number.
  The CSV rule for the process number is in [Bulk Import CSV](../07_data_and_seed/BULK_IMPORT_CSV.md).
- Member operations record provider and local outcomes.

## States and Transitions

Lifecycle states are `active` and `archived`.
Access states are `none`, `pending_invite`, `invite_expired`, `active`, `blocked`, and `sync_error`.
Teacher access modes are `platform` and `scheduler_only`.
Access operation types are `create_invitation`, `revoke_invitation`, `revoke_membership`, `change_role`, `resend_invitation`, `restore_access`, and `block_access`.
Access operation statuses are `pending`, `clerk_succeeded`, `local_committed`, `failed`, `compensated`, `compensation_failed`, and `support_required`.
Access operations use compensating states when provider and local commits diverge.
Clerk webhook events use `received`, `processing`, `processed`, `ignored`, `retryable_failed`, `sync_error`, and `dead_letter`.

## Failure Modes

- Missing or invalid Clerk credentials return an authentication error.
- An inactive or blocked membership cannot access tenant routes.
- A teacher without a profile cannot access teacher routes.
- A provider operation failure remains visible for retry or support.

## Verification Procedure

1. Open `/members` as an administrator.
2. Create, resend, block, restore, or retry a member action.
3. Verify the local status and operation record.
4. Test a teacher-only account on `/my-schedules` and `/my-availability`; `/config` redirects it to the teacher default route.

## Source Map

- Models: `backend/app/models.py`
- Dependencies: `backend/app/api/deps.py`
- API: `backend/app/api/v1/endpoints/members.py`
- Services: `backend/app/services/member_service.py`, `clerk_sync.py`, `member_webhook_service.py`, `member_reconciliation_service.py`, `member_access_operation_service.py`
- Tests: `backend/tests/integration/committed/test_members_api.py`, `backend/tests/integration/committed/test_webhooks.py`, `backend/tests/unit/test_clerk_sync.py`

## Related Documents

- [Professional Education](PROFESSIONAL_EDUCATION.md)
- [Routes and Permissions](../06_frontend_ux/ROUTES_AND_PERMISSIONS.md)

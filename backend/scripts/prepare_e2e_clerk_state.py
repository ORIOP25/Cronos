from __future__ import annotations

import asyncio
import json
import sys
from contextlib import redirect_stdout
from datetime import UTC, date, datetime, time
from io import StringIO

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.db.database import SessionLocal
from app.services.foundation_service import FoundationService
from scripts.e2e_clerk_state import (
    E2EClerkPreflightError,
    E2EClerkPrepResult,
    SdkClerkDirectory,
    config_from_env,
    prepare_e2e_clerk_state,
    purge_stale_disposable_users,
)


async def _ensure_default_legal_acceptance(
    db: AsyncSession,
    result: E2EClerkPrepResult,
) -> None:
    """Seed the shared E2E organization past the legal gate.

    The onboarding tests create fresh organizations and accept the documents
    through the UI. The shared organization used by the remaining E2E suite
    is infrastructure, so its current acceptance must be prepared before
    admin and teacher sessions start in parallel.
    """
    from app.legal import CURRENT_DPA_VERSION, CURRENT_PRIVACY_VERSION, CURRENT_TERMS_VERSION

    acceptance = await db.scalar(
        select(models.OrganizationLegalAcceptance).where(
            models.OrganizationLegalAcceptance.organization_id == result.organization_id,
            models.OrganizationLegalAcceptance.terms_version == CURRENT_TERMS_VERSION,
            models.OrganizationLegalAcceptance.dpa_version == CURRENT_DPA_VERSION,
            models.OrganizationLegalAcceptance.privacy_version == CURRENT_PRIVACY_VERSION,
        )
    )
    if acceptance is not None:
        return

    db.add(
        models.OrganizationLegalAcceptance(
            organization_id=result.organization_id,
            accepted_by_membership_id_snapshot=result.admin_membership_id,
            authority_confirmed=True,
            terms_version=CURRENT_TERMS_VERSION,
            dpa_version=CURRENT_DPA_VERSION,
            privacy_version=CURRENT_PRIVACY_VERSION,
        )
    )
    await db.flush()


def _default_foundation_data() -> schemas.FoundationDraftData:
    return schemas.FoundationDraftData(
        school_start_date=date(2025, 9, 15),
        school_hard_end_date=date(2026, 7, 31),
        repair_stability_window_days=14,
        days_of_week=[0, 1, 2, 3, 4],
        opening_time=time(8, 0),
        closing_time=time(18, 0),
        slot_duration_minutes=50,
        break_duration_minutes=0,
        lunch_window_start=time(12, 0),
        lunch_window_end=time(14, 0),
        lunch_min_duration_minutes=60,
        automatic_holidays_enabled=False,
    )


async def _ensure_default_foundation(db: AsyncSession, result: E2EClerkPrepResult) -> None:
    organization = await db.get(models.Organization, result.organization_id)
    if organization is None:
        raise RuntimeError(
            f"Organization {result.organization_id} not found after Clerk preparation"
        )
    if organization.foundation_status == models.OrganizationFoundationStatus.COMPLETED:
        return

    service = FoundationService(db)
    draft = await service.get_draft(organization.id)
    saved_draft = await service.save_draft(
        organization.id,
        schemas.FoundationDraftWrite(
            expected_version=draft.version,
            current_step=9,
            data=_default_foundation_data(),
        ),
        result.admin_membership_id,
    )
    await service.complete_foundation(
        organization.id,
        schemas.FoundationCompleteCommand(
            expected_version=saved_draft.version,
            confirmed=True,
        ),
        result.admin_membership_id,
    )


async def _main() -> int:
    try:
        config = config_from_env()
    except E2EClerkPreflightError as exc:
        print(f"E2E Clerk preflight failed: {exc}", file=sys.stderr)
        return 1

    directory = SdkClerkDirectory()
    try:
        removed = await purge_stale_disposable_users(
            directory,
            keep_emails={config.admin_email, config.teacher_email},
            now_ms=int(datetime.now(UTC).timestamp() * 1000),
        )
    except E2EClerkPreflightError as exc:
        print(f"E2E Clerk preflight failed: {exc}", file=sys.stderr)
        return 1
    # stdout carries only the JSON result that the workflow parses.
    print(f"Removed {removed} stale disposable Clerk test users.", file=sys.stderr)

    async with SessionLocal() as db:
        try:
            result = await prepare_e2e_clerk_state(
                db,
                directory=directory,
                config=config,
            )
            # The workflow parses this script's stdout as JSON. The settings
            # service emits an informational grid event on stdout, so keep
            # that implementation detail out of the machine-readable output.
            with redirect_stdout(StringIO()):
                await _ensure_default_legal_acceptance(db, result)
                await _ensure_default_foundation(db, result)
            await db.commit()
        except E2EClerkPreflightError as exc:
            await db.rollback()
            print(f"E2E Clerk preflight failed: {exc}", file=sys.stderr)
            return 1
        except Exception as exc:
            await db.rollback()
            print(f"E2E Clerk state preparation failed: {exc}", file=sys.stderr)
            return 1

    print(json.dumps(result.asdict(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))

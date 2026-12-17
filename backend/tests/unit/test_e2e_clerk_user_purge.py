from types import SimpleNamespace

import pytest

from scripts.e2e_clerk_state import (
    ClerkTestUser,
    E2EClerkPreflightError,
    SdkClerkDirectory,
    purge_stale_disposable_users,
    stale_disposable_user_ids,
)

HOUR_MS = 3_600_000
NOW_MS = 1_800_000_000_000
KEEP = {"cronos-ci-admin+clerk_test@example.com", "cronos-ci-teacher+clerk_test@example.com"}


def user(user_id, email, age_ms):
    return ClerkTestUser(id=user_id, email=email, created_at_ms=NOW_MS - age_ms)


def test_only_old_disposable_test_users_are_stale():
    users = [
        user("old", "cronos-beta-abc+clerk_test@example.com", 2 * HOUR_MS),
        user("fresh", "cronos-beta-def+clerk_test@example.com", HOUR_MS - 1),
        user("admin", "cronos-ci-admin+clerk_test@example.com", 90 * 24 * HOUR_MS),
        user("person", "rodrigo@example.pt", 90 * 24 * HOUR_MS),
        user("no-email", None, 90 * 24 * HOUR_MS),
    ]

    assert stale_disposable_user_ids(users, keep_emails=KEEP, now_ms=NOW_MS) == ["old"]


def test_kept_emails_match_without_case_or_spaces():
    users = [user("admin", " Cronos-CI-Admin+clerk_test@example.com ", 2 * HOUR_MS)]

    assert stale_disposable_user_ids(users, keep_emails=KEEP, now_ms=NOW_MS) == []


class FakeUserDirectory:
    def __init__(self, users):
        self.users = users
        self.deleted = []

    async def list_test_users(self):
        return self.users

    async def delete_user(self, user_id):
        self.deleted.append(user_id)


@pytest.mark.asyncio
async def test_purge_deletes_the_stale_users_and_reports_the_count():
    directory = FakeUserDirectory(
        [
            user("old-1", "cronos-onboarding-1+clerk_test@example.com", 3 * HOUR_MS),
            user("old-2", "cronos-invite-2+clerk_test@example.com", 5 * HOUR_MS),
            user("fresh", "cronos-invite-3+clerk_test@example.com", 60_000),
        ]
    )

    removed = await purge_stale_disposable_users(directory, keep_emails=KEEP, now_ms=NOW_MS)

    assert removed == 2
    assert directory.deleted == ["old-1", "old-2"]


class ProviderError(Exception):
    def __init__(self, status_code):
        super().__init__(f"provider status {status_code}")
        self.status_code = status_code


def directory_whose_delete_fails_with(status_code):
    def delete(*, user_id):
        raise ProviderError(status_code)

    return SdkClerkDirectory(sdk=SimpleNamespace(users=SimpleNamespace(delete=delete)))


@pytest.mark.asyncio
async def test_a_user_that_a_parallel_run_already_deleted_does_not_stop_the_purge():
    await directory_whose_delete_fails_with(404).delete_user("gone")


@pytest.mark.asyncio
async def test_any_other_delete_failure_stops_the_purge():
    with pytest.raises(E2EClerkPreflightError):
        await directory_whose_delete_fails_with(500).delete_user("user")

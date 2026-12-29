async def test_professor_cannot_read_status_or_mutate_scheduler(
    async_client,
    clerk_teacher_headers,
):
    # W10: the scheduler read routes are direction-only in every school.
    requests = [
        await async_client.get(
            "/api/v1/scheduler/status",
            headers=clerk_teacher_headers,
        ),
        await async_client.post(
            "/api/v1/scheduler/generate",
            json={},
            headers=clerk_teacher_headers,
        ),
        await async_client.post(
            "/api/v1/scheduler/jobs/1/cancel",
            headers=clerk_teacher_headers,
        ),
        await async_client.post(
            "/api/v1/scheduler/drafts/1/approve",
            headers=clerk_teacher_headers,
        ),
        await async_client.post(
            "/api/v1/scheduler/drafts/1/reject",
            headers=clerk_teacher_headers,
        ),
    ]

    assert [response.status_code for response in requests] == [403] * len(requests)

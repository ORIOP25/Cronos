import { http, HttpResponse } from 'msw'

export const handlers = [
  http.get('*/api/v1/school/calendar-events/', () => HttpResponse.json([])),
  http.get('*/api/v1/readiness/prevalidation', () => (
    HttpResponse.json({ status: 'READY', fingerprint: null, issues: [] })
  )),
  http.get('*/api/v1/role-types', () => HttpResponse.json([])),
  http.get('*/api/v1/role-settings', () => HttpResponse.json({ role_weeks_per_year: 40, role_margin_percent: 50 })),
  http.get('*/api/v1/meetings', () => HttpResponse.json([])),
  http.get('*/api/v1/teachers/:teacherId/roles', () => HttpResponse.json([])),
  http.get('*/api/v1/teachers/:teacherId/roles/week', ({ params, request }) => {
    const url = new URL(request.url)
    return HttpResponse.json({
      teacher_id: Number(params.teacherId),
      week_start: url.searchParams.get('week_start') ?? '',
      week: 1,
      entries: [],
    })
  }),
]

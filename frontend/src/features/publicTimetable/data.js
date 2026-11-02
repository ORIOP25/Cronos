import { useQuery } from '@tanstack/react-query'

// The public timetable has no login and no organization: it uses native fetch,
// like the contact form, and keys its queries by the secret link token.
function publicTimetableEndpoint(token) {
  const apiBaseUrl = (import.meta.env.VITE_API_BASE_URL || '/api/v1').replace(/\/$/, '')
  return `${apiBaseUrl}/public/timetables/${encodeURIComponent(token)}`
}

async function getJson(url) {
  const response = await fetch(url)
  let data = {}
  try { data = await response.json() } catch { /* Empty or non-JSON response. */ }
  if (response.ok) return data
  const error = new Error(data.detail?.message || 'Public timetable request failed.')
  error.response = { status: response.status, data }
  throw error
}

export function isUnavailableLink(error) {
  return error?.response?.status === 404
}

export function usePublicTimetable(token) {
  return useQuery({
    queryKey: ['public-timetable', token],
    enabled: Boolean(token),
    queryFn: () => getJson(publicTimetableEndpoint(token)),
    retry: (failureCount, error) => !isUnavailableLink(error) && failureCount < 2,
  })
}

export function usePublicClassWeek(token, classId, weekStart) {
  return useQuery({
    queryKey: ['public-timetable', token, 'week', classId, weekStart],
    enabled: Boolean(token && classId && weekStart),
    queryFn: () => {
      const params = new URLSearchParams({ class_id: classId, week_start: weekStart })
      return getJson(`${publicTimetableEndpoint(token)}/week?${params}`)
    },
  })
}

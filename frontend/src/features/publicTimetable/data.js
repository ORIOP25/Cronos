import { useQuery } from '@tanstack/react-query'
import { getJson, isUnavailableLink } from '../../utils/publicRequest'

function publicTimetableEndpoint(token) {
  const apiBaseUrl = (import.meta.env.VITE_API_BASE_URL || '/api/v1').replace(/\/$/, '')
  return `${apiBaseUrl}/public/timetables/${encodeURIComponent(token)}`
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

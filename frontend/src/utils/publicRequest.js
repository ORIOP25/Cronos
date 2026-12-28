// The public timetable and free rooms pages have no login and no organization:
// they use native fetch, like the contact form, and key their queries by the
// secret link token.
export async function getJson(url) {
  const response = await fetch(url)
  let data = {}
  try { data = await response.json() } catch { /* Empty or non-JSON response. */ }
  if (response.ok) return data
  const error = new Error(data.detail?.message || 'Public request failed.')
  error.response = { status: response.status, data }
  throw error
}

export function isUnavailableLink(error) {
  return error?.response?.status === 404
}

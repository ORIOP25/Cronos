import { readdir, readFile, rm, writeFile } from 'node:fs/promises'
import { extname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

export const TEXT_EXTENSIONS = new Set(['.json', '.xml', '.txt', '.log', '.html', '.trace', '.md'])
const AUTH_STATE_NAME = /(?:storage[-_]?state|auth[-_]?state|\.auth)/i
// A trace holds cookies and tokens. The HTML report copies each one as `data/<hash>.zip`.
const PLAYWRIGHT_TRACE_NAME = /\.zip$/i
// The HTML report embeds its own data as a zip that text redaction cannot reach.
const EMBEDDED_ZIP = 'data:application/zip;base64,'
// Credentials that no variable holds: signed tickets, and the token of a browser in Clerk development.
const SESSION_TOKEN = /eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]+|dvb_\w+/g
const SECRET_NAME = /(?:SECRET|TOKEN|PASSWORD|KEY|AUTHORIZATION|COOKIE|DATABASE_URL)/i

export function redactSecrets(content, secrets) {
  return [...new Set(secrets.filter((value) => typeof value === 'string' && value.length > 0))]
    .sort((left, right) => right.length - left.length)
    .reduce((result, secret) => result.split(secret).join('[REDACTED]'), content)
}

// Every configured credential of the CI job, by variable name.
export function configuredSecrets(environment) {
  return [...new Set(Object.entries(environment)
    .filter(([name, value]) => value && SECRET_NAME.test(name))
    .map(([, value]) => value))]
}

// Uploaded CI artifacts never keep sessions or traces, and text keeps no credential.
export async function sanitizeDirectory(directory, secrets) {
  let entries
  try {
    entries = await readdir(directory, { withFileTypes: true })
  } catch (error) {
    if (error.code === 'ENOENT') return
    throw error
  }
  await Promise.all(entries.map(async (entry) => {
    const path = join(directory, entry.name)
    if (entry.isSymbolicLink()) throw new Error('Artifact symbolic links are forbidden')
    if (AUTH_STATE_NAME.test(entry.name) || PLAYWRIGHT_TRACE_NAME.test(entry.name)) {
      await rm(path, { force: true, recursive: entry.isDirectory() })
      return
    }
    if (entry.isDirectory()) return sanitizeDirectory(path, secrets)
    if (!TEXT_EXTENSIONS.has(extname(entry.name).toLowerCase())) return
    const before = await readFile(path, 'utf8')
    if (before.includes(EMBEDDED_ZIP)) {
      await rm(path, { force: true })
      return
    }
    const after = redactSecrets(before, secrets).replace(SESSION_TOKEN, '[REDACTED]')
    if (after !== before) await writeFile(path, after)
  }))
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const secrets = configuredSecrets(process.env)
  const directories = process.argv.slice(2)
  try {
    await Promise.all(directories.map((directory) => sanitizeDirectory(directory, secrets)))
  } catch (error) {
    // CI uploads after a failure too, so a half-clean directory must not survive.
    await Promise.all(directories.map((directory) => rm(directory, { force: true, recursive: true })))
    throw error
  }
}

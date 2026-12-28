import { existsSync, readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs'
import { dirname, join, posix, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { planFor } from './test-plan.mjs'

// Machine-readable repository map and context CLI for agents.
// `build` regenerates agent-index.json from the source files; searches read
// the index; `tests` combines planFor, imported tests and feature metadata.

export const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')

const INDEX_FILE = 'agent-index.json'
const INDEX_VERSION = 1

export const HELP = `Uso: node scripts/agent-context.mjs <comando> [argumentos]

Comandos:
  build                          Escreve o snapshot agent-index.json na raiz (as consultas não dependem dele)
  <termo> [mais termos]          Cartão de contexto; lê o código e constrói o índice em memória
  tests <path> [path...]         Testes e comandos de prova; lê o código e constrói o índice em memória
  help, --help                   Mostra esta ajuda

Exemplos:
  node scripts/agent-context.mjs build
  node scripts/agent-context.mjs faltas
  node scripts/agent-context.mjs progressao
  node scripts/agent-context.mjs tests backend/app/services/course_service.py
`

const byText = (a, b) => (a < b ? -1 : a > b ? 1 : 0)
const posixPath = (value) => value.replaceAll('\\', '/')
const fold = (value) => value.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase()

function readText(root, relativePath) {
  return readFileSync(join(root, relativePath), 'utf8').replaceAll('\r\n', '\n')
}

function listFiles(root, relativeDir, accept, skipDirs = new Set()) {
  const files = []
  const visit = (dir) => {
    let entries
    try {
      entries = readdirSync(join(root, dir), { withFileTypes: true })
    } catch {
      return
    }
    for (const entry of entries.sort((a, b) => byText(a.name, b.name))) {
      const relativePath = dir ? `${dir}/${entry.name}` : entry.name
      if (entry.isDirectory()) {
        if (!skipDirs.has(entry.name)) visit(relativePath)
      } else if (entry.isFile() && accept(relativePath)) {
        files.push(relativePath)
      }
    }
  }
  visit(relativeDir)
  return files.sort(byText)
}

function lineCounter(text) {
  const starts = [0]
  for (let index = 0; index < text.length; index++) {
    if (text.charCodeAt(index) === 10) starts.push(index + 1)
  }
  return (offset) => {
    let low = 0
    let high = starts.length - 1
    while (low < high) {
      const middle = (low + high + 1) >> 1
      if (starts[middle] <= offset) low = middle
      else high = middle - 1
    }
    return low + 1
  }
}

function skipString(text, start) {
  const quote = text[start]
  const triple = quote.repeat(3)
  if (text.startsWith(triple, start)) {
    const end = text.indexOf(triple, start + 3)
    return end === -1 ? text.length - 1 : end + 2
  }
  for (let index = start + 1; index < text.length; index++) {
    if (text[index] === '\\') {
      index++
      continue
    }
    if (text[index] === quote) return index
  }
  return text.length - 1
}

function readStringLiteral(text, start) {
  const quote = text[start]
  if (quote !== '"' && quote !== "'") throw new Error('string literal expected')
  let value = ''
  for (let index = start + 1; index < text.length; index++) {
    const char = text[index]
    if (char === '\\') {
      const next = text[index + 1]
      const escapes = { n: '\n', t: '\t', r: '\r' }
      value += escapes[next] ?? next
      index++
      continue
    }
    if (char === quote) return { value, end: index }
    value += char
  }
  throw new Error('unterminated string literal')
}

function skipTrivia(text, position, { hash = false, slash = false } = {}) {
  let index = position
  while (index < text.length) {
    const char = text[index]
    if (char === ' ' || char === '\t' || char === '\n' || char === '\r') {
      index++
      continue
    }
    if (hash && char === '#') {
      while (index < text.length && text[index] !== '\n') index++
      continue
    }
    if (slash && char === '/' && text[index + 1] === '/') {
      while (index < text.length && text[index] !== '\n') index++
      continue
    }
    if (slash && char === '/' && text[index + 1] === '*') {
      const end = text.indexOf('*/', index + 2)
      index = end === -1 ? text.length : end + 2
      continue
    }
    break
  }
  return index
}

function findMatching(text, openIndex, { open = '(', close = ')', hash = false, slash = false } = {}) {
  let depth = 0
  let index = openIndex
  while (index < text.length) {
    const char = text[index]
    if (hash && char === '#') {
      while (index < text.length && text[index] !== '\n') index++
      continue
    }
    if (slash && char === '/' && text[index + 1] === '/') {
      while (index < text.length && text[index] !== '\n') index++
      continue
    }
    if (slash && char === '/' && text[index + 1] === '*') {
      const end = text.indexOf('*/', index + 2)
      index = end === -1 ? text.length : end + 2
      continue
    }
    if (char === '"' || char === "'" || (slash && char === '`')) {
      index = skipString(text, index) + 1
      continue
    }
    if (char === open) depth++
    else if (char === close) {
      depth--
      if (depth === 0) return index
    }
    index++
  }
  return -1
}

function normalizePath(raw) {
  let path = raw.replaceAll('\\', '/')
  if (!path.startsWith('/')) path = `/${path}`
  path = path.replace(/\/+/g, '/')
  if (path.length > 1 && path.endsWith('/')) path = path.slice(0, -1)
  return path
}

function firstPathLiteral(args) {
  let index = skipTrivia(args, 0, { hash: true })
  if (args[index] === '"' || args[index] === "'") {
    return readStringLiteral(args, index).value
  }
  const keyword = /^path\s*=\s*/.exec(args.slice(index))
  if (keyword) {
    index = skipTrivia(args, index + keyword[0].length, { hash: true })
    if (args[index] === '"' || args[index] === "'") {
      return readStringLiteral(args, index).value
    }
  }
  for (let position = 0; position < args.length; position++) {
    const char = args[position]
    if (char === '"' || char === "'") {
      const literal = readStringLiteral(args, position)
      if (literal.value === '' || literal.value.startsWith('/')) return literal.value
      position = literal.end
    }
  }
  return null
}

function parseRouters(text) {
  const routers = new Map()
  const regex = /^[ \t]*([A-Za-z_]\w*)\s*=\s*APIRouter\s*\(/gm
  for (const match of text.matchAll(regex)) {
    const open = match.index + match[0].length - 1
    const close = findMatching(text, open, { hash: true })
    if (close === -1) throw new Error(`unterminated APIRouter call at offset ${match.index}`)
    const args = text.slice(open + 1, close)
    const prefix = /\bprefix\s*=\s*(["'])((?:\\.|(?!\1)[\s\S])*?)\1/.exec(args)
    routers.set(match[1], prefix ? prefix[2] : '')
  }
  return routers
}

function extractHandler(text, start, lineOf, where) {
  let position = start
  while (position < text.length) {
    position = skipTrivia(text, position, { hash: true })
    if (text[position] !== '@') break
    position++
    while (
      position < text.length
      && text[position] !== '\n'
      && text[position] !== '('
      && !/\s/.test(text[position])
    ) {
      position++
    }
    const afterName = skipTrivia(text, position, { hash: true })
    if (text[afterName] === '(') {
      const close = findMatching(text, afterName, { hash: true })
      if (close === -1) throw new Error(`unterminated decorator in ${where}`)
      position = close + 1
    } else {
      position = afterName
    }
  }
  const match = /^(?:async\s+)?def\s+([A-Za-z_]\w*)/.exec(text.slice(position))
  if (!match) throw new Error(`no handler after decorator in ${where}`)
  return { handler: match[1], line: lineOf(position) }
}

function parseDecoratorRoutes(text, routerPrefixes, { file, routerNames }) {
  const lineOf = lineCounter(text)
  const routes = []
  const regex = /@([A-Za-z_]\w*)\.(get|post|put|patch|delete)\s*\(/g
  for (const match of text.matchAll(regex)) {
    const routerName = match[1]
    if (routerNames && !routerNames.has(routerName)) continue
    const method = match[2].toUpperCase()
    const open = match.index + match[0].length - 1
    const close = findMatching(text, open, { hash: true })
    if (close === -1) {
      throw new Error(`unterminated @${routerName}.${match[2]} in ${file}:${lineOf(match.index)}`)
    }
    const args = text.slice(open + 1, close)
    const routePath = firstPathLiteral(args)
    if (routePath === null) {
      throw new Error(`route path not found in ${file}:${lineOf(match.index)}`)
    }
    const { handler, line } = extractHandler(
      text,
      close + 1,
      lineOf,
      `${file}:${lineOf(match.index)}`,
    )
    routes.push({
      method,
      routerName,
      routerPrefix: routerPrefixes.get(routerName) ?? '',
      routePath,
      handler,
      file,
      line,
    })
  }
  return routes
}

function parseIncludes(text) {
  const includes = new Map()
  const regex = /([A-Za-z_]\w*)\.include_router\s*\(/g
  for (const match of text.matchAll(regex)) {
    const open = match.index + match[0].length - 1
    const close = findMatching(text, open, { hash: true })
    if (close === -1) throw new Error(`unterminated include_router at offset ${match.index}`)
    const args = text.slice(open + 1, close)
    const target = /^\s*([A-Za-z_]\w*)\.([A-Za-z_]\w*)/.exec(args)
    if (!target) continue
    const prefix = /\bprefix\s*=\s*["']([^"']*)["']/.exec(args)
    includes.set(`${target[1]}.${target[2]}`, prefix ? prefix[1] : '')
  }
  return includes
}

function parseMainIncludePrefix(mainText, configText) {
  const regex = /app\.include_router\s*\(/g
  for (const match of mainText.matchAll(regex)) {
    const open = match.index + match[0].length - 1
    const close = findMatching(mainText, open, { hash: true })
    if (close === -1) continue
    const args = mainText.slice(open + 1, close)
    const literal = /\bprefix\s*=\s*["']([^"']*)["']/.exec(args)
    if (literal) return literal[1]
    if (/\bprefix\s*=\s*settings\.API_V1_STR\b/.test(args)) {
      const config = /\bAPI_V1_STR\b\s*(?::[^=\n]+)?=\s*["']([^"']*)["']/.exec(configText)
      if (config) return config[1]
    }
  }
  return '/api/v1'
}

function buildRoutes(root) {
  const configText = readText(root, 'backend/app/config.py')
  const mainText = readText(root, 'backend/app/main.py')
  const apiBase = parseMainIncludePrefix(mainText, configText)

  const mainRoutes = parseDecoratorRoutes(mainText, new Map([['app', '']]), {
    file: 'backend/app/main.py',
    routerNames: new Set(['app']),
  }).map((route) => ({
    method: route.method,
    path: normalizePath(route.routePath),
    handler: route.handler,
    file: route.file,
    line: route.line,
  }))

  const apiText = readText(root, 'backend/app/api/api.py')
  const includes = parseIncludes(apiText)
  const endpointDir = 'backend/app/api/v1/endpoints'
  const endpointFiles = listFiles(root, endpointDir, (path) => path.endsWith('.py'), new Set(['__pycache__']))
  const routes = []
  for (const file of endpointFiles) {
    const module = posix.basename(file).replace(/\.py$/, '')
    const text = readText(root, file)
    const routers = parseRouters(text)
    const rawRoutes = parseDecoratorRoutes(text, routers, {
      file,
      routerNames: new Set(routers.keys()),
    })
    for (const route of rawRoutes) {
      const key = `${module}.${route.routerName}`
      if (!includes.has(key)) continue
      const path = normalizePath([
        '',
        apiBase,
        includes.get(key) ?? '',
        route.routerPrefix,
        route.routePath,
      ].join('/'))
      routes.push({
        method: route.method,
        path,
        handler: route.handler,
        file,
        line: route.line,
      })
    }
  }

  const all = [...routes, ...mainRoutes]
  all.sort((a, b) => (
    byText(a.path, b.path)
      || byText(a.method, b.method)
      || byText(a.file, b.file)
      || a.line - b.line
      || byText(a.handler, b.handler)
  ))
  return all
}

function buildTables(root) {
  const files = ['backend/app/models.py', 'backend/app/scheduler/infrastructure/models.py']
  const tables = []
  for (const file of files) {
    const text = readText(root, file)
    const lineOf = lineCounter(text)
    const lines = text.split('\n')
    const classRegex = /^class\s+([A-Za-z_]\w*)\s*\(([^)]*)\)\s*:/gm
    for (const match of text.matchAll(classRegex)) {
      const bases = match[2].split(',').map((base) => base.trim())
      if (!bases.includes('Base')) continue
      const classLine = lineOf(match.index)
      let endLine = lines.length
      for (let index = classLine; index < lines.length; index++) {
        const line = lines[index]
        if (line.length > 0 && !/^\s/.test(line)) {
          endLine = index
          break
        }
      }
      let table = null
      for (let index = classLine; index < endLine; index++) {
        const found = /^\s+__tablename__\s*=\s*["']([^"']+)["']/.exec(lines[index])
        if (found) {
          table = found[1]
          break
        }
      }
      if (!table) continue
      const columns = []
      for (let index = classLine; index < endLine; index++) {
        const found = /^ {4}([A-Za-z_]\w*)\s*(?::[^=\n]+)?=\s*(?:mapped_column|Column)\s*\(/.exec(lines[index])
        if (found && !columns.includes(found[1])) columns.push(found[1])
      }
      tables.push({ table, model: match[1], file, line: classLine, columns })
    }
  }
  tables.sort((a, b) => byText(a.table, b.table) || byText(a.model, b.model))
  return tables
}

function buildSymbols(root) {
  const symbols = {}
  const backendFiles = listFiles(
    root,
    'backend/app',
    (path) => path.endsWith('.py'),
    new Set(['__pycache__', 'tests', 'test']),
  )
  for (const file of backendFiles) {
    const text = readText(root, file)
    const lineOf = lineCounter(text)
    const list = []
    for (const match of text.matchAll(/^(?:async\s+)?def\s+([A-Za-z_]\w*)/gm)) {
      list.push({ name: match[1], kind: 'function', line: lineOf(match.index) })
    }
    for (const match of text.matchAll(/^class\s+([A-Za-z_]\w*)/gm)) {
      list.push({ name: match[1], kind: 'class', line: lineOf(match.index) })
    }
    if (list.length) {
      list.sort((a, b) => a.line - b.line || byText(a.name, b.name))
      symbols[file] = list
    }
  }
  const frontendFiles = listFiles(
    root,
    'frontend/src',
    (path) => /\.(js|jsx)$/.test(path),
    new Set(['test', '__tests__', 'assets', 'node_modules']),
  ).filter((file) => !/\.(test|spec)\.(js|jsx)$/.test(file))
  for (const file of frontendFiles) {
    const text = readText(root, file)
    const lineOf = lineCounter(text)
    const list = []
    for (const match of text.matchAll(/^(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)/gm)) {
      list.push({ name: match[1], kind: 'function', line: lineOf(match.index) })
    }
    for (const match of text.matchAll(/^export\s+(?:const|let)\s+([A-Za-z_$][\w$]*)\s*=/gm)) {
      list.push({ name: match[1], kind: 'const', line: lineOf(match.index) })
    }
    if (list.length) {
      list.sort((a, b) => a.line - b.line || byText(a.name, b.name))
      symbols[file] = list
    }
  }
  return Object.fromEntries(Object.keys(symbols).sort(byText).map((file) => [file, symbols[file]]))
}

function backendImportSources(root, text) {
  const sources = new Set()
  const addImport = (module, names) => {
    const parts = module.split('.')
    const base = `backend/${parts.join('/')}`
    const moduleFile = `${base}.py`
    if (existsSync(join(root, moduleFile))) sources.add(moduleFile)
    for (const name of names) {
      const subFile = `${base}/${name}.py`
      if (existsSync(join(root, subFile))) sources.add(subFile)
      const subInit = `${base}/${name}/__init__.py`
      if (existsSync(join(root, subInit))) sources.add(subInit)
    }
  }

  const fromRegex = /^[ \t]*from\s+(app(?:\.[A-Za-z_]\w*)*)\s+import\s+/gm
  for (const match of text.matchAll(fromRegex)) {
    const start = match.index + match[0].length
    let namesText
    if (text[start] === '(') {
      const close = findMatching(text, start, { hash: true })
      if (close === -1) continue
      namesText = text.slice(start + 1, close)
    } else {
      let end = start
      while (end < text.length) {
        const lineEnd = text.indexOf('\n', end)
        const stop = lineEnd === -1 ? text.length : lineEnd
        const line = text.slice(end, stop)
        end = stop
        if (!line.trimEnd().endsWith('\\')) break
        end = Math.min(text.length, stop + 1)
      }
      namesText = text.slice(start, end).replace(/\\\n/g, ' ')
    }
    const cleaned = namesText.replace(/#[^\n]*/g, '')
    const names = cleaned
      .split(',')
      .map((part) => part.trim().split(/\s+as\s+/)[0].trim())
      .filter((name) => /^[A-Za-z_]\w*$/.test(name))
    addImport(match[1], names)
  }

  const importRegex = /^[ \t]*import\s+(app(?:\.[A-Za-z_]\w*)*)(?:\s+as\s+[A-Za-z_]\w*)?/gm
  for (const match of text.matchAll(importRegex)) {
    addImport(match[1], [])
  }
  return sources
}

function frontendImportSpecifiers(text) {
  const specifiers = new Set()
  for (const match of text.matchAll(/\bfrom\s+['"](\.[^'"]+)['"]/g)) specifiers.add(match[1])
  for (const match of text.matchAll(/^\s*import\s+['"](\.[^'"]+)['"]/gm)) specifiers.add(match[1])
  for (const match of text.matchAll(/\bvi\.mock\(\s*['"](\.[^'"]+)['"]/g)) specifiers.add(match[1])
  for (const match of text.matchAll(/\bimport\(\s*['"](\.[^'"]+)['"]/g)) specifiers.add(match[1])
  return specifiers
}

function resolveFrontendTestImport(root, testFile, specifier) {
  const base = posix.normalize(posix.join(posix.dirname(testFile), specifier))
  const candidates = [
    base,
    `${base}.js`,
    `${base}.jsx`,
    `${base}.css`,
    `${base}/index.js`,
    `${base}/index.jsx`,
  ]
  for (const candidate of candidates) {
    if (!candidate.startsWith('frontend/src/')) continue
    if (candidate.startsWith('frontend/src/test/')) continue
    const absolute = join(root, candidate)
    if (existsSync(absolute) && statSync(absolute).isFile()) return candidate
  }
  return null
}

function buildTestsBySource(root) {
  const map = new Map()
  const add = (source, testPath) => {
    if (!map.has(source)) map.set(source, new Set())
    map.get(source).add(testPath)
  }

  const backendTests = listFiles(
    root,
    'backend/tests',
    (path) => path.endsWith('.py'),
    new Set(['__pycache__']),
  )
  for (const testPath of backendTests) {
    const text = readText(root, testPath)
    for (const source of backendImportSources(root, text)) add(source, testPath)
  }

  const frontendTests = listFiles(
    root,
    'frontend/src/test',
    (path) => /\.(js|jsx)$/.test(path),
    new Set(['__pycache__']),
  )
  for (const testPath of frontendTests) {
    const text = readText(root, testPath)
    for (const specifier of frontendImportSpecifiers(text)) {
      const source = resolveFrontendTestImport(root, testPath, specifier)
      if (source) add(source, testPath)
    }
  }

  const result = {}
  for (const source of [...map.keys()].sort(byText)) {
    result[source] = [...map.get(source)].sort(byText)
  }
  return result
}

function findObjectBrace(text, regex) {
  const match = regex.exec(text)
  if (!match) throw new Error(`constant not found: ${regex}`)
  return match.index + match[0].length - 1
}

function topLevelKeys(text, braceIndex, { python }) {
  const lineOf = lineCounter(text)
  const keys = []
  let index = braceIndex + 1
  let depth = 1
  while (index < text.length && depth > 0) {
    const char = text[index]
    if (python && char === '#') {
      while (index < text.length && text[index] !== '\n') index++
      continue
    }
    if (!python && char === '/' && text[index + 1] === '/') {
      while (index < text.length && text[index] !== '\n') index++
      continue
    }
    if (!python && char === '/' && text[index + 1] === '*') {
      const end = text.indexOf('*/', index + 2)
      index = end === -1 ? text.length : end + 2
      continue
    }
    if (char === '"' || char === "'" || (!python && char === '`')) {
      if (depth === 1 && char !== '`') {
        const literal = readStringLiteral(text, index)
        const after = skipTrivia(text, literal.end + 1, python ? { hash: true } : { slash: true })
        if (text[after] === ':') keys.push({ key: literal.value, line: lineOf(index) })
        index = literal.end + 1
        continue
      }
      index = skipString(text, index) + 1
      continue
    }
    if (depth === 1 && !python && /[A-Za-z_$]/.test(char)) {
      let end = index
      while (end < text.length && /[\w$]/.test(text[end])) end++
      const identifier = text.slice(index, end)
      const after = skipTrivia(text, end, { slash: true })
      if (text[after] === ':') keys.push({ key: identifier, line: lineOf(index) })
      index = end
      continue
    }
    if (char === '{' || char === '(' || char === '[') depth++
    else if (char === '}' || char === ')' || char === ']') depth--
    index++
  }
  return keys
}

function catalogKeys(root, file, regex, python) {
  const text = readText(root, file)
  return topLevelKeys(text, findObjectBrace(text, regex), { python })
}

function buildErrors(root) {
  const backendFile = 'backend/app/core/error_catalog.py'
  const frontendFile = 'frontend/src/utils/apiErrors.js'
  const backendText = readText(root, backendFile)
  const frontendText = readText(root, frontendFile)
  const entries = new Map()
  const addReference = (code, side, reference) => {
    if (!entries.has(code)) entries.set(code, {})
    const entry = entries.get(code)
    if (!entry[side]) entry[side] = reference
  }

  for (const { key, line } of topLevelKeys(
    backendText,
    findObjectBrace(backendText, /\bPUBLIC_ERROR_CATALOG\s*(?::[^=\n]+)?=\s*\{/),
    { python: true },
  )) {
    addReference(key, 'backend', `${backendFile}:${line}`)
  }

  const spreadLine = (marker) => {
    const offset = backendText.indexOf(marker)
    return offset === -1 ? null : backendText.slice(0, offset).split('\n').length
  }
  const blockLine = spreadLine('BLOCK_ERROR_MESSAGES.items()')
  if (blockLine) {
    for (const { key } of catalogKeys(
      root,
      'backend/app/core/subject_blocks.py',
      /\bBLOCK_ERROR_MESSAGES\s*=\s*\{/,
      true,
    )) {
      addReference(key, 'backend', `${backendFile}:${blockLine}`)
    }
  }
  const ruleLine = spreadLine('RULE_ERROR_MESSAGES.items()')
  if (ruleLine) {
    for (const { key } of catalogKeys(
      root,
      'backend/app/scheduler/domain/school_rules.py',
      /\bRULE_ERROR_MESSAGES\s*=\s*\{/,
      true,
    )) {
      addReference(`SCHOOL_RULE_${key}`, 'backend', `${backendFile}:${ruleLine}`)
    }
  }

  for (const { key, line } of topLevelKeys(
    frontendText,
    findObjectBrace(frontendText, /\bconst\s+PRESENTATIONS\s*=\s*\{/),
    { python: false },
  )) {
    addReference(key, 'frontend', `${frontendFile}:${line}`)
  }

  return Object.fromEntries([...entries.keys()].sort(byText).map((code) => [code, entries.get(code)]))
}

const GLOSSARY_ALIASES = {
  'Falta': ['faltas', 'absence', 'occurrence', 'occurrences', 'substitution'],
  'Substituição': ['substituicoes', 'substitution', 'cover'],
  'Sumário': ['sumarios', 'lesson log', 'lesson logs', 'lesson_log', 'lessonlog'],
  'Sumários no Cronos': ['sumarios', 'lesson logs switch'],
  'Aprovação de aulas': ['aprovacao de aulas', 'lesson approval', 'lesson approvals'],
  'Turma': ['turmas', 'class', 'classes'],
  'Horário': ['horarios', 'schedule', 'schedules', 'timetable'],
  'Equipa': ['equipa', 'equipas', 'team', 'members'],
  'Progressão': ['progressao', 'progression'],
  'Aula conjunta': ['aulas conjuntas', 'joint lesson', 'joint lessons', 'joint'],
  'Grupo de alunos': ['grupos de alunos', 'student group', 'student groups'],
  'Disponibilidade': ['disponibilidade', 'availability'],
  'Cargos': ['cargos', 'role hours', 'roles'],
  'Edifício': ['edificios', 'building', 'buildings'],
  'Reunião': ['reunioes', 'meeting', 'meetings'],
  'Regra da escola': ['regras', 'school rule', 'school rules'],
  'Fundação (Foundation)': ['fundacao', 'foundation'],
  'Tipo de sala': ['tipos de sala', 'room type', 'room types'],
  'Módulo': ['modulos', 'module', 'modules'],
  'Bloco': ['blocos', 'block', 'blocks'],
  'Presença': ['presenca', 'presence'],
}

function buildGlossary(root) {
  const text = readText(root, 'documentation/00_getting_started/GLOSSARY.md')
  const entries = []
  for (const rawLine of text.split('\n')) {
    const line = rawLine.trim()
    if (!line.startsWith('|')) continue
    const cells = line.split('|').slice(1, -1).map((cell) => cell.trim())
    if (cells.length < 3) continue
    const termMatch = /^\*\*(.+?)\*\*$/.exec(cells[0])
    if (!termMatch) continue
    const pt = termMatch[1].trim()
    const en = cells[1].replace(/\*\*/g, '').trim()
    const definition = cells[2].trim()
    if (!pt || !en) continue
    const entry = { pt, en, definition }
    if (GLOSSARY_ALIASES[pt]) entry.aliases = GLOSSARY_ALIASES[pt]
    entries.push(entry)
  }
  return entries
}

const FEATURES = [
  {
    id: 'faltas',
    aliases: [
      'faltas', 'falta', 'absence', 'absences', 'occurrences', 'occurrence',
      'substituicoes', 'substituicao', 'substitution', 'substitutions',
    ],
    files: [
      'backend/app/api/v1/endpoints/occurrences.py',
      'backend/app/scheduler/infrastructure/occurrences.py',
      'backend/app/scheduler/infrastructure/absence_period.py',
      'backend/app/scheduler/domain/substitution.py',
      'backend/app/scheduler/domain/lesson_time.py',
      'frontend/src/pages/Occurrences.jsx',
      'frontend/src/features/operations/',
      'frontend/src/components/LessonLogModal.jsx',
      'frontend/src/components/WeekGrid.jsx',
    ],
    tests: [
      'backend/tests/integration/committed/test_scheduler_v1_occurrences.py',
      'backend/tests/integration/committed/test_absence_period_api.py',
      'backend/tests/integration/committed/test_occurrences_substitution_summary.py',
      'backend/tests/unit/test_lesson_time_rule.py',
      'backend/tests/unit/test_substitution_v1.py',
      'frontend/src/test/OccurrencesTabs.test.jsx',
      'frontend/src/test/AbsencePeriod.test.jsx',
      'frontend/src/test/LessonLogModal.test.jsx',
    ],
    guides: [
      'documentation/04_operational_features/LESSON_EXECUTION.md',
      'documentation/04_operational_features/OCCURRENCES_AND_SUBSTITUTIONS.md',
      'documentation/09_ops_observability/OCCURRENCE_RECONCILIATION.md',
    ],
  },
  {
    id: 'horarios',
    aliases: [
      'horarios', 'horario', 'schedules', 'schedule', 'timetable', 'timetables',
      'geracao de horarios', 'scheduler', 'gerar horario',
    ],
    files: [
      'backend/app/api/v1/endpoints/scheduler.py',
      'backend/app/api/v1/endpoints/schedule.py',
      'backend/app/api/v1/endpoints/readiness.py',
      'backend/app/services/schedule_service.py',
      'backend/app/scheduler/',
      'frontend/src/pages/Schedules.jsx',
      'frontend/src/pages/MySchedules.jsx',
      'frontend/src/features/scheduling/data.js',
      'frontend/src/features/readiness/data.js',
      'frontend/src/components/schedules/',
      'frontend/src/components/WeekGrid.jsx',
    ],
    tests: [
      'backend/tests/integration/committed/test_scheduler_v1_api.py',
      'backend/tests/integration/committed/test_scheduler_v1_lifecycle.py',
      'backend/tests/integration/committed/test_scheduler_status.py',
      'frontend/src/test/SchedulesSchedulerFlow.test.jsx',
      'frontend/src/test/MySchedules.test.jsx',
      'frontend/src/test/GenerationStatusPanel.test.jsx',
      'frontend/e2e/scheduler/generation.spec.js',
    ],
    guides: [
      'documentation/03_scheduler_engine/README.md',
      'documentation/03_scheduler_engine/SCHEDULER_V1_TECH_SPEC_V2.md',
      'documentation/03_scheduler_engine/SCHEDULE_PRIORITIES_TECH_SPEC.md',
    ],
  },
  {
    id: 'progressao',
    aliases: ['progressao', 'progression', 'progress', 'progresso'],
    files: [
      'frontend/src/pages/Progression.jsx',
      'frontend/src/features/progression/data.js',
      'backend/app/api/v1/endpoints/progression.py',
      'backend/app/services/progression_service.py',
      'backend/app/scheduler/domain/progression.py',
    ],
    tests: [
      'frontend/src/test/Progression.test.jsx',
      'backend/tests/integration/committed/test_progression_api.py',
      'backend/tests/unit/test_progression.py',
      'backend/tests/unit/test_scheduler_progress_domain.py',
      'frontend/e2e/progression/progression.spec.js',
    ],
    guides: ['documentation/04_operational_features/LESSON_APPROVAL_AND_PROGRESS.md'],
  },
  {
    id: 'regras',
    aliases: ['regras', 'regra', 'school rules', 'school_rules', 'rules', 'rule'],
    files: [
      'frontend/src/pages/SchoolRules.jsx',
      'frontend/src/features/schoolRules/',
      'backend/app/api/v1/endpoints/school_rules.py',
      'backend/app/services/school_rule_service.py',
      'backend/app/scheduler/domain/school_rules.py',
      'backend/app/scheduler/domain/rule_primitives.py',
      'backend/app/scheduler/domain/rule_shortfalls.py',
    ],
    tests: [
      'frontend/src/test/SchoolRules.test.jsx',
      'frontend/src/test/RuleForm.test.jsx',
      'backend/tests/integration/committed/test_school_rules_api.py',
      'backend/tests/unit/test_school_rules.py',
      'backend/tests/unit/test_school_rule_sentences.py',
      'frontend/e2e/config/rules.spec.js',
    ],
    guides: ['documentation/02_domain_model/SCHOOL_CONFIGURATION.md'],
  },
  {
    id: 'equipa',
    aliases: ['equipa', 'equipas', 'members', 'member', 'team', 'membros', 'membro'],
    files: [
      'frontend/src/pages/Members.jsx',
      'frontend/src/features/members/',
      'backend/app/api/v1/endpoints/members.py',
      'backend/app/api/v1/endpoints/webhooks.py',
      'backend/app/services/member_service.py',
      'backend/app/services/member_access_operation_service.py',
      'backend/app/services/clerk_access_service.py',
    ],
    tests: [
      'frontend/src/test/Members.test.jsx',
      'backend/tests/integration/committed/test_members_api.py',
      'backend/tests/integration/committed/test_webhooks.py',
      'backend/tests/unit/test_member_capability_policy.py',
      'backend/tests/unit/test_member_saga_coordinator.py',
      'frontend/e2e/members/invitations.spec.js',
    ],
    guides: ['documentation/02_domain_model/MEMBERS_AND_ACCESS.md'],
  },
  {
    id: 'catalogo',
    aliases: [
      'turmas', 'turma', 'cursos', 'curso', 'catalog', 'catalogo', 'classes', 'class',
      'courses', 'course', 'subjects', 'subject', 'rooms', 'room', 'disciplinas',
    ],
    files: [
      'frontend/src/pages/Courses.jsx',
      'frontend/src/pages/CourseDetails.jsx',
      'frontend/src/pages/ClassDetails.jsx',
      'frontend/src/pages/Subjects.jsx',
      'frontend/src/pages/Rooms.jsx',
      'frontend/src/features/catalog/',
      'frontend/src/components/Forms/',
      'backend/app/api/v1/endpoints/courses.py',
      'backend/app/api/v1/endpoints/classes.py',
      'backend/app/api/v1/endpoints/subjects.py',
      'backend/app/api/v1/endpoints/rooms.py',
      'backend/app/services/course_service.py',
      'backend/app/services/class_service.py',
      'backend/app/services/subject_service.py',
      'backend/app/services/room_service.py',
      'backend/app/services/resource_removal.py',
    ],
    tests: [
      'frontend/src/test/Courses.test.jsx',
      'frontend/src/test/CourseForm.test.jsx',
      'frontend/src/test/ClassDetails.test.jsx',
      'frontend/src/test/SubjectForm.test.jsx',
      'frontend/src/test/Rooms.test.jsx',
      'backend/tests/integration/committed/test_courses_endpoints.py',
      'backend/tests/integration/committed/test_classes_crud.py',
      'backend/tests/integration/committed/test_subjects_crud.py',
      'backend/tests/integration/committed/test_rooms_crud.py',
      'backend/tests/integration/committed/test_resource_removal.py',
      'backend/tests/unit/test_class_curriculum.py',
    ],
    guides: [
      'documentation/02_domain_model/PROFESSIONAL_EDUCATION.md',
      'documentation/05_backend_api/RESOURCE_REMOVAL.md',
    ],
  },
  {
    id: 'fundacao',
    aliases: [
      'fundacao', 'foundation', 'config', 'configuracao', 'school config', 'school settings',
      'settings', 'escola config',
    ],
    files: [
      'frontend/src/pages/Foundation.jsx',
      'frontend/src/pages/FoundationWaiting.jsx',
      'frontend/src/pages/SchoolConfig.jsx',
      'frontend/src/features/foundation/',
      'frontend/src/features/schoolConfig/',
      'backend/app/api/v1/endpoints/foundation.py',
      'backend/app/api/v1/endpoints/org_settings.py',
      'backend/app/services/foundation_service.py',
      'backend/app/services/settings_service.py',
      'backend/app/services/grid_change_service.py',
      'backend/app/services/grid_version_service.py',
    ],
    tests: [
      'frontend/src/test/Foundation.test.jsx',
      'frontend/src/test/SchoolConfigBuildings.test.jsx',
      'frontend/src/test/SchoolConfigLessonSwitches.test.jsx',
      'backend/tests/contracts/test_foundation_service.py',
      'backend/tests/contracts/test_foundation_endpoints.py',
      'backend/tests/integration/committed/test_org_settings_endpoints.py',
      'backend/tests/integration/committed/test_grid_change_proposal.py',
      'frontend/e2e/foundation/foundation.spec.js',
    ],
    guides: [
      'documentation/02_domain_model/SCHOOL_CONFIGURATION.md',
      'documentation/00_getting_started/ONBOARDING.md',
    ],
  },
  {
    id: 'importacao',
    aliases: [
      'importacao', 'imports', 'import', 'bulk import', 'importacao csv', 'csv',
      'importar',
    ],
    files: [
      'frontend/src/pages/BulkImport.jsx',
      'frontend/src/features/imports/',
      'backend/app/api/v1/endpoints/imports.py',
      'backend/app/services/bulk_import_service.py',
      'backend/app/services/bulk_import_policy.py',
      'backend/app/services/availability_proposal_import.py',
      'backend/app/services/availability_proposal_policy.py',
      'backend/app/services/school_plan_service.py',
      'backend/app/services/school_plan_policy.py',
      'backend/app/services/workbook_reader.py',
    ],
    tests: [
      'frontend/src/test/BulkImport.test.jsx',
      'frontend/src/test/AvailabilityProposalImport.test.jsx',
      'frontend/src/test/SchoolPlanImport.test.jsx',
      'backend/tests/integration/committed/test_bulk_import.py',
      'backend/tests/integration/committed/test_school_plan.py',
      'backend/tests/integration/committed/test_availability_proposal_import.py',
      'backend/tests/unit/test_bulk_import_policy.py',
      'frontend/e2e/readiness/school-plan-import.spec.js',
    ],
    guides: ['documentation/07_data_and_seed/BULK_IMPORT_CSV.md'],
  },
  {
    id: 'disponibilidade',
    aliases: [
      'disponibilidade', 'availability', 'minha disponibilidade', 'disponibilidade da turma',
      'class availability', 'teacher availability',
    ],
    files: [
      'frontend/src/pages/MyAvailability.jsx',
      'frontend/src/components/TeacherAvailabilityModal.jsx',
      'frontend/src/components/AvailabilityGrid.jsx',
      'frontend/src/components/AvailabilityEditorModal.jsx',
      'frontend/src/hooks/useAvailabilityDraft.js',
      'backend/app/api/v1/endpoints/teachers.py',
      'backend/app/services/availability_matrix_service.py',
      'backend/app/services/availability_grid_marks.py',
      'backend/app/services/class_availability_service.py',
    ],
    tests: [
      'frontend/src/test/MyAvailability.test.jsx',
      'frontend/src/test/TeacherAvailabilityModal.test.jsx',
      'frontend/src/test/AvailabilityGrid.test.jsx',
      'frontend/src/test/ClassAvailabilityModal.test.jsx',
      'backend/tests/integration/committed/test_teacher_role_regression.py',
      'backend/tests/integration/committed/test_class_availability.py',
      'backend/tests/unit/test_availability_marks.py',
      'backend/tests/unit/test_availability_proposal_policy.py',
      'frontend/e2e/availability/marks.spec.js',
    ],
    guides: [
      'documentation/02_domain_model/CLASS_AVAILABILITY_TECH_SPEC.md',
      'documentation/02_domain_model/TEACHER_AVAILABILITY_IMPORT_TECH_SPEC.md',
    ],
  },
  {
    id: 'cargos',
    aliases: [
      'cargos', 'cargo', 'roles', 'role', 'reunioes', 'reuniao', 'meetings', 'meeting',
      'diretor de turma', 'diretor de curso',
    ],
    files: [
      'frontend/src/features/roles/',
      'backend/app/api/v1/endpoints/roles.py',
      'backend/app/api/v1/endpoints/meetings.py',
      'backend/app/services/role_service.py',
      'backend/app/services/meeting_service.py',
      'backend/app/scheduler/domain/role_capacity.py',
    ],
    tests: [
      'frontend/src/test/TeacherRoles.test.jsx',
      'frontend/src/test/MeetingForm.test.jsx',
      'backend/tests/integration/committed/test_roles_meetings_api.py',
      'backend/tests/unit/test_scheduler_roles_v1.py',
      'frontend/e2e/roles/roles.spec.js',
    ],
    guides: ['documentation/02_domain_model/SCHOOL_CONFIGURATION.md'],
  },
  {
    id: 'edificios',
    aliases: [
      'edificios', 'edificio', 'building', 'buildings', 'tipos de sala', 'tipo de sala',
      'room types', 'room type',
    ],
    files: [
      'backend/app/api/v1/endpoints/buildings.py',
      'backend/app/api/v1/endpoints/room_types.py',
      'backend/app/services/building_service.py',
      'backend/app/services/room_type_service.py',
      'frontend/src/features/schoolConfig/SchoolConfigSections.jsx',
      'frontend/src/components/RoomTypesModal.jsx',
      'frontend/src/components/RoomTypeBadge.jsx',
    ],
    tests: [
      'backend/tests/integration/committed/test_school_buildings.py',
      'backend/tests/integration/committed/test_room_types.py',
      'backend/tests/integration/committed/test_room_type_merge.py',
      'frontend/src/test/SchoolConfigBuildings.test.jsx',
      'frontend/src/test/SchoolConfigRoomTypes.test.jsx',
      'frontend/src/test/RoomTypesModal.test.jsx',
      'frontend/e2e/config/buildings.spec.js',
    ],
    guides: ['documentation/02_domain_model/SCHOOL_CONFIGURATION.md'],
  },
  {
    id: 'grupos-de-alunos',
    aliases: [
      'grupos de alunos', 'grupo de alunos', 'student groups', 'student group', 'groups',
      'grupos', 'grupo',
    ],
    files: [
      'frontend/src/features/studentGroups/',
      'backend/app/api/v1/endpoints/student_groups.py',
      'backend/app/services/student_group_service.py',
      'backend/app/services/student_group_policy.py',
      'backend/app/scheduler/domain/group_slots.py',
    ],
    tests: [
      'frontend/src/test/StudentGroups.test.jsx',
      'frontend/src/test/StudentGroupForm.test.jsx',
      'backend/tests/integration/committed/test_student_groups.py',
      'backend/tests/integration/committed/test_group_lessons.py',
      'backend/tests/integration/committed/test_student_groups_schema.py',
      'frontend/e2e/config/groups.spec.js',
    ],
    guides: ['documentation/02_domain_model/SCHOOL_CONFIGURATION.md'],
  },
  {
    id: 'aulas-conjuntas',
    aliases: [
      'aulas conjuntas', 'aula conjunta', 'joint lessons', 'joint lesson', 'joint',
      'juncao', 'aula conjunta',
    ],
    files: [
      'backend/app/api/v1/endpoints/joint_lesson_groups.py',
      'backend/app/services/joint_lesson_service.py',
      'backend/app/services/joint_lesson_policy.py',
      'backend/app/scheduler/infrastructure/group_lessons.py',
    ],
    tests: [
      'backend/tests/integration/committed/test_joint_lesson_groups.py',
      'backend/tests/integration/committed/test_joint_lesson_engine.py',
      'backend/tests/unit/test_joint_lesson_policy.py',
      'frontend/e2e/readiness/joint-lessons.spec.js',
    ],
    guides: ['documentation/02_domain_model/JOINT_LESSONS_TECH_SPEC.md'],
  },
  {
    id: 'sumarios',
    aliases: [
      'sumarios', 'sumario', 'lesson logs', 'lesson log', 'lesson_log', 'lessonlog',
      'aprovacao de aulas', 'aprovacao', 'lesson approval', 'lesson approvals',
      'approval', 'divida', 'debt', 'horas em divida',
    ],
    files: [
      'frontend/src/pages/LessonApprovals.jsx',
      'frontend/src/pages/MyProgress.jsx',
      'frontend/src/features/operations/lessonApprovals.js',
      'frontend/src/components/LessonLogModal.jsx',
      'backend/app/api/v1/endpoints/lesson_approvals.py',
      'backend/app/services/lesson_approval_service.py',
      'backend/app/scheduler/domain/debt.py',
      'backend/app/scheduler/infrastructure/progress.py',
      'backend/app/scheduler/infrastructure/operations.py',
    ],
    tests: [
      'frontend/src/test/LessonApprovals.test.jsx',
      'frontend/src/test/MyProgress.test.jsx',
      'frontend/src/test/LessonLogModal.test.jsx',
      'backend/tests/integration/committed/test_lesson_approval.py',
      'backend/tests/integration/committed/test_scheduler_v1_progress.py',
      'backend/tests/integration/committed/test_scheduler_v1_operations.py',
      'backend/tests/unit/test_scheduler_debt_domain.py',
      'backend/tests/unit/test_scheduler_progress_domain.py',
    ],
    guides: [
      'documentation/04_operational_features/LESSON_APPROVAL_AND_PROGRESS.md',
      'documentation/04_operational_features/LESSON_EXECUTION.md',
    ],
  },
  {
    id: 'dashboard',
    aliases: [
      'dashboard', 'painel', 'operational dashboard', 'preparation dashboard', 'inicio',
    ],
    files: [
      'frontend/src/pages/Dashboard.jsx',
      'frontend/src/features/dashboard/',
      'frontend/src/components/dashboard/',
      'backend/app/api/v1/endpoints/dashboard.py',
      'backend/app/api/v1/endpoints/analytics.py',
      'backend/app/services/dashboard_service.py',
      'backend/app/scheduler/domain/dashboard_insights.py',
    ],
    tests: [
      'frontend/src/test/Dashboard.test.jsx',
      'frontend/src/test/PreparationDashboard.test.jsx',
      'frontend/src/test/dashboardInsights.test.js',
      'backend/tests/integration/committed/test_dashboard_lessons.py',
      'backend/tests/unit/test_dashboard_insights_rule.py',
      'frontend/e2e/dashboard/dashboard.spec.js',
    ],
    guides: ['documentation/04_operational_features/OPERATIONAL_DASHBOARD.md'],
  },
  {
    id: 'horario-publico',
    aliases: [
      'horario publico', 'public timetable', 'public class timetable', 'salas livres',
      'free rooms', 'salas-livres', 'horario da turma',
    ],
    files: [
      'frontend/src/pages/PublicTimetable.jsx',
      'frontend/src/pages/FreeRooms.jsx',
      'frontend/src/features/publicTimetable/',
      'frontend/src/features/freeRooms/',
      'frontend/src/features/schoolConfig/PublicTimetableSection.jsx',
      'frontend/src/features/schoolConfig/FreeRoomsSection.jsx',
      'backend/app/api/v1/endpoints/public_timetable.py',
      'backend/app/api/v1/endpoints/free_rooms.py',
      'backend/app/services/public_timetable_service.py',
      'backend/app/services/free_rooms_service.py',
      'backend/app/scheduler/domain/public_timetable.py',
      'backend/app/scheduler/domain/free_rooms.py',
    ],
    tests: [
      'frontend/src/test/PublicTimetable.test.jsx',
      'frontend/src/test/FreeRooms.test.jsx',
      'frontend/src/test/SchoolConfigPublicTimetable.test.jsx',
      'frontend/src/test/SchoolConfigFreeRooms.test.jsx',
      'backend/tests/unit/test_public_timetable_projection.py',
      'backend/tests/unit/test_free_rooms.py',
      'backend/tests/integration/committed/test_public_timetable_api.py',
      'backend/tests/integration/committed/test_free_rooms_api.py',
      'frontend/e2e/public-timetable/public-timetable.spec.js',
      'frontend/e2e/public-timetable/free-rooms.spec.js',
    ],
    guides: ['documentation/02_domain_model/PUBLIC_CLASS_TIMETABLE_TECH_SPEC.md'],
  },
  {
    id: 'tutorial',
    aliases: ['tutorial', 'guia', 'guide', 'tutorial run'],
    files: ['frontend/src/pages/Guide.jsx', 'frontend/src/features/tutorial/'],
    tests: [
      'frontend/src/test/GuidePage.test.jsx',
      'frontend/src/test/TutorialWorkspace.test.jsx',
      'frontend/e2e/tutorial/tutorial-local.spec.js',
      'frontend/e2e/foundation/tutorial-13steps-navigation.spec.js',
    ],
    guides: ['documentation/00_getting_started/ONBOARDING.md'],
  },
  {
    id: 'autenticacao-legal-sessao',
    aliases: [
      'autenticacao', 'authentication', 'login', 'sessao', 'session', 'legal',
      'legal acceptance', 'aceitacao legal', 'sign in', 'sign up', 'registo', 'conta',
    ],
    files: [
      'frontend/src/pages/SignInPage.jsx',
      'frontend/src/pages/SignUpPage.jsx',
      'frontend/src/pages/ForgotPasswordPage.jsx',
      'frontend/src/components/auth/',
      'frontend/src/features/onboarding/',
      'frontend/src/features/organization/',
      'frontend/src/features/legal/',
      'frontend/src/routeGuards.jsx',
      'backend/app/api/v1/endpoints/session.py',
      'backend/app/api/v1/endpoints/legal.py',
      'backend/app/services/session_bootstrap_service.py',
      'backend/app/services/legal_acceptance_service.py',
      'backend/app/services/clerk_sync.py',
    ],
    tests: [
      'frontend/src/test/SignUpPage.test.jsx',
      'frontend/src/test/PasswordRecovery.test.jsx',
      'frontend/src/test/AppRouteGuards.test.jsx',
      'frontend/src/test/LegalDocumentLayout.test.jsx',
      'backend/tests/integration/committed/test_legal_acceptance.py',
      'backend/tests/unit/test_session_bootstrap_service.py',
      'backend/tests/unit/test_clerk_sync.py',
      'frontend/e2e/auth/session.spec.js',
      'frontend/e2e/auth/rbac.spec.js',
    ],
    guides: [
      'documentation/02_domain_model/MEMBERS_AND_ACCESS.md',
      'documentation/06_frontend_ux/ROUTES_AND_PERMISSIONS.md',
    ],
  },
  {
    id: 'contacto-marketing',
    aliases: ['contacto', 'contact', 'marketing', 'site', 'homepage', 'turnstile', 'email'],
    files: [
      'frontend/src/pages/marketing/',
      'frontend/src/features/contact/',
      'frontend/src/features/marketing/',
      'backend/app/contact/',
      'backend/app/api/v1/endpoints/contact.py',
    ],
    tests: [
      'frontend/src/test/ContactQuestionnaire.test.jsx',
      'frontend/src/test/MarketingSections.test.jsx',
      'backend/tests/unit/test_contact_service.py',
      'backend/tests/unit/test_contact_endpoint.py',
      'frontend/e2e/marketing-public.spec.js',
    ],
    guides: [
      'documentation/01_system_architecture/RUNTIME_FLOWS.md',
      'documentation/09_ops_observability/CLOUD_OPERATIONS.md',
    ],
  },
  {
    id: 'edicao-manual-aulas',
    aliases: [
      'edicao manual de aulas', 'manual edit', 'manual edits', 'lesson edit', 'lesson edits',
      'lesson-edit', 'lesson_edits', 'mover aula', 'mudar aula', 'desfazer mudanca',
    ],
    files: [
      'backend/app/api/v1/endpoints/lesson_edits.py',
      'backend/app/scheduler/domain/manual_edit.py',
      'backend/app/scheduler/infrastructure/manual_edit.py',
      'frontend/src/components/schedules/CreateLessonModal.jsx',
      'frontend/src/components/schedules/LessonPlaces.jsx',
      'frontend/src/components/schedules/LessonHistory.jsx',
      'frontend/src/components/schedules/RemoveLessonConfirm.jsx',
    ],
    tests: [
      'backend/tests/unit/test_manual_edit_v1.py',
      'backend/tests/integration/committed/test_lesson_places_api.py',
      'backend/tests/integration/committed/test_lesson_move_api.py',
      'backend/tests/integration/committed/test_lesson_create_remove_api.py',
      'frontend/src/test/LessonPlaces.test.jsx',
      'frontend/src/test/LessonHistory.test.jsx',
      'frontend/src/test/CreateLessonModal.test.jsx',
      'frontend/src/test/SchedulesLessonMove.test.jsx',
      'frontend/e2e/scheduler/manual-edit.spec.js',
    ],
    guides: ['documentation/03_scheduler_engine/README.md'],
  },
]

function buildFeatures() {
  return FEATURES
    .map((feature) => ({
      id: feature.id,
      aliases: [...new Set(feature.aliases)],
      files: [...new Set(feature.files)],
      tests: [...new Set(feature.tests)],
      guides: [...new Set(feature.guides)],
    }))
    .sort((a, b) => byText(a.id, b.id))
}

export function buildIndex(root = ROOT) {
  return {
    version: INDEX_VERSION,
    generatedBy: 'scripts/agent-context.mjs',
    routes: buildRoutes(root),
    tables: buildTables(root),
    symbols: buildSymbols(root),
    testsBySource: buildTestsBySource(root),
    features: buildFeatures(),
    errors: buildErrors(root),
    glossary: buildGlossary(root),
  }
}

export function renderIndex(index) {
  return `${JSON.stringify(index, null, 2)}\n`
}

function queryInfo(query) {
  const normalized = fold(query).trim()
  return {
    normalized,
    tokens: normalized.split(/\s+/).filter((token) => token.length >= 3),
  }
}

function matchesAliases(info, values) {
  if (!info.normalized) return false
  const list = values.filter(Boolean).map(fold)
  if (list.some((alias) => (
    alias === info.normalized
    || alias.includes(info.normalized)
    || (alias.length >= 4 && info.normalized.includes(alias))
  ))) return true
  return info.tokens.length > 1 && info.tokens.every((token) => list.some((alias) => alias.includes(token)))
}

export function searchContext(index, terms) {
  const query = terms.join(' ').trim()
  const info = queryInfo(query)
  if (!info.normalized) {
    return { query, features: [], routes: [], symbols: [], tables: [], errors: [], glossary: [] }
  }

  const features = index.features.filter((feature) => (
    matchesAliases(info, [feature.id, ...feature.aliases])
  ))

  const expansions = new Set([info.normalized, ...info.tokens])
  for (const feature of features) {
    for (const alias of [feature.id, ...feature.aliases]) {
      const folded = fold(alias)
      if (folded.length >= 3) expansions.add(folded)
      for (const token of folded.split(/\s+/)) {
        if (token.length >= 4) expansions.add(token)
      }
    }
  }
  const termsList = [...expansions].sort(byText)

  const fieldMatches = (value) => {
    const haystack = fold(value)
    return termsList.some((term) => term.length >= 3 && haystack.includes(term))
  }
  const aliasMatches = (values) => (
    matchesAliases(info, values)
    || termsList.some((term) => term.length >= 3 && values.filter(Boolean).some((value) => fold(value).includes(term)))
  )

  const routes = index.routes.filter((route) => fieldMatches(route.path) || fieldMatches(route.handler))

  const symbols = []
  for (const [file, entries] of Object.entries(index.symbols)) {
    for (const entry of entries) {
      const name = fold(entry.name)
      const foldedFile = fold(file)
      let score = 0
      if (name === info.normalized) score = 100
      else if (name.includes(info.normalized)) score = 80
      else if (termsList.some((term) => term.length >= 3 && name.includes(term))) score = 60
      else if (foldedFile.includes(info.normalized)) score = 40
      else if (termsList.some((term) => term.length >= 3 && foldedFile.includes(term))) score = 20
      if (score > 0) symbols.push({ ...entry, file, score })
    }
  }
  symbols.sort((a, b) => (
    b.score - a.score
      || byText(a.file, b.file)
      || a.line - b.line
      || byText(a.name, b.name)
  ))

  const tables = index.tables.filter((entry) => fieldMatches(entry.table) || fieldMatches(entry.model))
  const errors = Object.entries(index.errors)
    .filter(([code]) => fieldMatches(code))
    .map(([code, references]) => ({ code, ...references }))
  const glossary = index.glossary.filter((entry) => (
    aliasMatches([entry.pt, entry.en, ...(entry.aliases ?? [])])
  ))

  return { query, features, routes, symbols, tables, errors, glossary }
}

function capped(list, limit, format) {
  const lines = list.slice(0, limit).map(format)
  if (list.length > limit) lines.push(`... (+${list.length - limit} omitidos)`)
  return lines
}

function formatContextCard(result) {
  const lines = [`Contexto para: ${result.query}`]
  const hasAny = result.features.length || result.routes.length || result.symbols.length
    || result.tables.length || result.errors.length || result.glossary.length
  if (!hasAny) {
    lines.push('', 'Sem resultados.')
    return lines.join('\n')
  }

  if (result.features.length) {
    lines.push('', `Funcionalidades (${result.features.length}):`)
    const features = capped(result.features, 5, (feature) => {
      const files = feature.files.slice(0, 8).join(', ')
      const suffix = feature.files.length > 8 ? ` (+${feature.files.length - 8} omitidos)` : ''
      const tests = feature.tests.slice(0, 6).join(', ')
      const testsSuffix = feature.tests.length > 6 ? ` (+${feature.tests.length - 6})` : ''
      const guides = feature.guides.slice(0, 4).join(', ')
      return [
        `- ${feature.id}`,
        `  ficheiros: ${files}${suffix}`,
        `  testes: ${tests}${testsSuffix}`,
        `  guias: ${guides}`,
      ].join('\n')
    })
    lines.push(...features)
  }

  if (result.routes.length) {
    lines.push('', `Rotas (${result.routes.length}):`)
    lines.push(...capped(result.routes, 20, (route) => (
      `- ${route.method} ${route.path} -> ${route.handler} (${route.file}:${route.line})`
    )))
  }

  if (result.symbols.length) {
    lines.push('', `Símbolos (${result.symbols.length}):`)
    lines.push(...capped(result.symbols, 20, (symbol) => (
      `- ${symbol.name} [${symbol.kind}] ${symbol.file}:${symbol.line}`
    )))
  }

  if (result.tables.length) {
    lines.push('', `Tabelas (${result.tables.length}):`)
    lines.push(...capped(result.tables, 20, (table) => {
      const shown = table.columns.slice(0, 6).join(', ')
      const more = table.columns.length > 6 ? ` (+${table.columns.length - 6})` : ''
      return `- ${table.table} (${table.model}) ${table.file}:${table.line} [${shown}${more}]`
    }))
  }

  if (result.errors.length) {
    lines.push('', `Códigos de erro (${result.errors.length}):`)
    lines.push(...capped(result.errors, 20, (entry) => {
      const refs = []
      if (entry.backend) refs.push(`backend ${entry.backend}`)
      if (entry.frontend) refs.push(`frontend ${entry.frontend}`)
      return `- ${entry.code}${refs.length ? ` (${refs.join('; ')})` : ''}`
    }))
  }

  if (result.glossary.length) {
    lines.push('', `Glossário (${result.glossary.length}):`)
    lines.push(...capped(result.glossary, 10, (entry) => `- ${entry.pt} → ${entry.en}`))
  }

  return lines.join('\n')
}

const isTestFile = (path) => (
  /(^|\/)test_[^/]+\.py$/.test(path)
  || /\.test\.(js|jsx)$/.test(path)
  || /\.spec\.js$/.test(path)
)

function featureMatchesPath(feature, path) {
  return feature.files.some((entry) => (
    entry.endsWith('/') ? path.startsWith(entry) : path === entry
  ))
}

function normalizeRepoPath(value) {
  let path = posixPath(value.trim())
  if (path.startsWith('./')) path = path.slice(2)
  return path
}

function testCommands(tests, plan) {
  const commands = []
  const unit = tests
    .filter((path) => path.startsWith('backend/tests/unit/'))
    .map((path) => path.slice('backend/'.length))
  const integration = tests
    .filter((path) => path.startsWith('backend/tests/') && !path.startsWith('backend/tests/unit/'))
    .map((path) => path.slice('backend/'.length))
  const frontend = tests
    .filter((path) => path.startsWith('frontend/src/test/'))
    .map((path) => path.slice('frontend/'.length))

  if (unit.length) {
    commands.push(`node scripts/test.mjs fast --compact --scope backend -- ${unit.join(' ')}`)
  }
  if (integration.length) {
    commands.push(`node scripts/test.mjs integration --compact -- ${integration.join(' ')}`)
  }
  if (frontend.length) {
    commands.push(`node scripts/test.mjs fast --compact --scope frontend -- ${frontend.join(' ')}`)
  }
  if (plan.browser) {
    if (plan.browserSpecs === 'all') {
      commands.push('node scripts/test.mjs e2e --compact')
      commands.push('node scripts/test.mjs e2e --compact --changed')
    } else if (plan.browserSpecs.length > 8) {
      commands.push('node scripts/test.mjs e2e --compact --changed')
    } else if (plan.browserSpecs.length) {
      commands.push(`node scripts/test.mjs e2e --compact -- ${plan.browserSpecs.join(' ')}`)
      commands.push('node scripts/test.mjs e2e --compact --changed')
    } else {
      commands.push('node scripts/test.mjs e2e --compact --changed')
    }
  }
  return commands
}

function testAllowedByPlan(path, plan) {
  if (path.startsWith('backend/')) return plan.backend === true
  if (path.startsWith('frontend/e2e/')) return plan.browser === true
  if (path.startsWith('frontend/src/test/')) return plan.frontend === true
  return false
}

export function recommendTests(index, paths, root = ROOT) {
  const normalized = paths.map(normalizeRepoPath)
  const plan = planFor({ changedPaths: normalized, weeklyGreen: true })
  const recommended = new Set()
  for (const path of normalized) {
    if (isTestFile(path) && existsSync(join(root, path))) recommended.add(path)
    for (const test of index.testsBySource[path] ?? []) recommended.add(test)
    for (const feature of index.features) {
      if (featureMatchesPath(feature, path)) {
        for (const test of feature.tests) recommended.add(test)
      }
    }
  }
  const tests = [...recommended]
    .filter((path) => isTestFile(path) && testAllowedByPlan(path, plan) && existsSync(join(root, path)))
    .sort(byText)
  return {
    paths: normalized,
    plan,
    tests,
    commands: testCommands(tests, plan),
  }
}

function formatBrowserSpecs(specs) {
  if (specs === 'all') return 'all'
  if (!specs.length) return 'nenhum'
  if (specs.length <= 8) return specs.join(' ')
  return `${specs.slice(0, 6).join(' ')} ... (+${specs.length - 6} omitidos)`
}

function formatTestsRecommendation(result) {
  const yes = (value) => (value ? 'sim' : 'não')
  const lines = [
    `Caminhos: ${result.paths.join(', ')}`,
    '',
    `Plano de CI/testes (weeklyGreen=true): backend=${yes(result.plan.backend)} frontend=${yes(result.plan.frontend)} runtime=${yes(result.plan.runtime)} browser=${yes(result.plan.browser)}`,
    `Motivo: ${result.plan.reason}`,
    `Browser specs: ${formatBrowserSpecs(result.plan.browserSpecs)}`,
    '',
  ]
  if (!result.tests.length) {
    lines.push('Sem testes diretamente ligados aos caminhos indicados.')
  } else {
    lines.push(`Testes recomendados (${result.tests.length}):`)
    lines.push(...capped(result.tests, 25, (path) => `- ${path}`))
  }
  lines.push('')
  if (result.commands.length) {
    lines.push('Comandos de prova:')
    lines.push(...result.commands.map((command) => `- ${command}`))
  } else {
    lines.push('Sem comandos de prova para estes caminhos.')
  }
  return lines.join('\n')
}

function formatSummary(index) {
  const symbolCount = Object.values(index.symbols).reduce((total, list) => total + list.length, 0)
  const mappedTests = new Set(Object.values(index.testsBySource).flat()).size
  return [
    `agent-index.json gerado (${INDEX_FILE}, versão ${index.version})`,
    `- rotas: ${index.routes.length}`,
    `- tabelas: ${index.tables.length}`,
    `- símbolos: ${symbolCount} em ${Object.keys(index.symbols).length} ficheiros`,
    `- fontes com testes mapeados: ${Object.keys(index.testsBySource).length} (${mappedTests} ficheiros de teste)`,
    `- features: ${index.features.length}`,
    `- códigos de erro: ${Object.keys(index.errors).length}`,
    `- termos de glossário: ${index.glossary.length}`,
  ].join('\n')
}

function main(argv) {
  if (!argv.length || argv[0] === '--help' || argv[0] === '-h' || argv[0] === 'help') {
    console.log(HELP)
    return
  }
  const [command, ...args] = argv
  try {
    if (command === 'build') {
      const index = buildIndex(ROOT)
      writeFileSync(join(ROOT, INDEX_FILE), renderIndex(index), 'utf8')
      console.log(formatSummary(index))
      return
    }
    if (command === 'tests') {
      if (!args.length) {
        throw new Error('indique pelo menos um caminho: node scripts/agent-context.mjs tests <path> [path...]')
      }
      const paths = args.map(normalizeRepoPath)
      const missing = paths.filter((path) => !existsSync(join(ROOT, path)))
      if (missing.length) throw new Error(`caminho não encontrado: ${missing.join(', ')}`)
      console.log(formatTestsRecommendation(recommendTests(buildIndex(ROOT), paths, ROOT)))
      return
    }
    const index = buildIndex(ROOT)
    console.log(formatContextCard(searchContext(index, [command, ...args])))
  } catch (error) {
    console.error(`agent-context: ${error.message}`)
    process.exitCode = 1
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main(process.argv.slice(2))
}

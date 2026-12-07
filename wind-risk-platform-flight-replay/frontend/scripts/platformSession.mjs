import { randomBytes, scrypt, scryptSync, timingSafeEqual } from 'node:crypto'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { join, resolve } from 'node:path'
import { promisify } from 'node:util'

const deriveKey = promisify(scrypt)
const cookieName = 'wind_platform_session'
const sessionSeconds = 8 * 60 * 60

const defaultStateDirectory = () => process.platform === 'win32'
  ? join(process.env.LOCALAPPDATA || homedir(), 'WindRiskPlatform')
  : join(process.env.XDG_STATE_HOME || join(homedir(), '.local', 'state'), 'wind-risk-platform')

function loadAccount() {
  let username = process.env.PLATFORM_LOGIN_USERNAME?.trim() || 'admin'
  const configuredPassword = process.env.PLATFORM_LOGIN_PASSWORD
  if (username.length > 128 || /[\r\n]/.test(username) || configuredPassword?.length > 512) {
    throw new Error('启动环境中的登录账号或密码格式无效。')
  }
  const salt = randomBytes(16).toString('hex')
  if (configuredPassword) {
    return { username, salt, digest: scryptSync(configuredPassword, salt, 32) }
  }

  const directory = process.env.PLATFORM_LOGIN_STATE_DIR || defaultStateDirectory()
  const accountPath = join(directory, 'platform-account.json')
  const readAccount = () => {
    const saved = JSON.parse(readFileSync(accountPath, 'utf8'))
    return { ...saved, digest: Buffer.from(saved.digest, 'hex') }
  }
  try { return readAccount() } catch (error) { if (error.code !== 'ENOENT') throw error }

  mkdirSync(directory, { recursive: true, mode: 0o700 })
  let password = randomBytes(18).toString('base64url')
  const credentials = join(directory, 'initial-login.txt')
  try {
    writeFileSync(credentials, `Username: ${username}\nPassword: ${password}\n`, { mode: 0o600, flag: 'wx' })
  } catch (error) {
    if (error.code !== 'EEXIST') throw error
    // Recover if a previous startup stopped after saving the initial login.
    const saved = /^Username: ([^\r\n]+)\r?\nPassword: ([\w-]+)\s*$/.exec(readFileSync(credentials, 'utf8'))
    if (!saved) throw new Error('无法读取初始登录文件。')
    username = saved[1]
    password = saved[2]
  }
  const digest = scryptSync(password, salt, 32)
  try {
    writeFileSync(accountPath, JSON.stringify({ username, salt, digest: digest.toString('hex') }), { mode: 0o600, flag: 'wx' })
  } catch (error) {
    if (error.code !== 'EEXIST') throw error
    return readAccount()
  }
  return { username, salt, digest }
}

const secure = req => req.socket.encrypted || req.headers['x-forwarded-proto'] === 'https'
const cookie = (req, value, seconds) =>
  `${cookieName}=${value}; Path=/; HttpOnly; SameSite=Lax; Max-Age=${seconds}${secure(req) ? '; Secure' : ''}`
const cookieValue = req => req.headers.cookie?.split(';').map(part => part.trim())
  .find(part => part.startsWith(cookieName + '='))?.slice(cookieName.length + 1)

function sameOrigin(req) {
  const site = req.headers['sec-fetch-site']
  if (site && site !== 'same-origin' && site !== 'none') return false
  const origin = req.headers.origin
  if (!origin) return true
  const host = URL.parse(origin)?.host
  if (!host) return false
  if (host === req.headers.host) return true
  // The tunnel can set the upstream Host to localhost. Fetch Metadata still
  // describes the browser's relationship to the public HTTPS origin.
  return site === 'same-origin' && secure(req) && /^localhost(?::\d+)?$/.test(req.headers.host || '')
    && req.headers['cf-visitor'] === '{"scheme":"https"}'
}

function reply(res, status, value) {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' })
  res.end(JSON.stringify(value))
}

async function readCredentials(req) {
  if (req.headers['content-type']?.split(';')[0] !== 'application/json') return null
  const chunks = []
  let length = 0
  for await (const chunk of req.iterator({ destroyOnReturn: false })) {
    length += chunk.length
    if (length > 4096) {
      req.resume()
      return null
    }
    chunks.push(chunk)
  }
  try { return JSON.parse(Buffer.concat(chunks).toString('utf8')) } catch { return null }
}

export function createPlatformSession({ account: readAccount = loadAccount } = {}) {
  const sessions = new Map()
  let account, enabled = false, attemptCount = 0, resetAttemptsAt = 0
  const revoke = token => {
    const session = sessions.get(token)
    if (!session) return
    sessions.delete(token)
    clearTimeout(session.timer)
    for (const socket of session.sockets) socket.destroy()
  }
  const sessionFor = req => sessions.get(cookieValue(req))

  async function login(req, res) {
    const input = await readCredentials(req)
    if (typeof input?.username !== 'string' || typeof input.password !== 'string' ||
        !input.username.trim() || !input.password || input.username.length > 128 || input.password.length > 512) {
      reply(res, 400, { detail: '请输入有效的账号和密码。' })
      return
    }
    const now = Date.now()
    if (now >= resetAttemptsAt) { attemptCount = 0; resetAttemptsAt = now + 60_000 }
    if (attemptCount >= 15) {
      res.setHeader('Retry-After', Math.ceil((resetAttemptsAt - now) / 1000))
      reply(res, 429, { detail: '尝试次数过多，请稍后重试。' })
      return
    }
    attemptCount++
    const digest = await deriveKey(input.password, account.salt, 32)
    if (!timingSafeEqual(digest, account.digest) || input.username.trim() !== account.username) {
      reply(res, 401, { detail: '账号或密码不正确。' })
      return
    }
    attemptCount = 0
    revoke(cookieValue(req))
    const token = randomBytes(32).toString('base64url')
    const timer = setTimeout(() => revoke(token), sessionSeconds * 1000).unref()
    sessions.set(token, { timer, sockets: new Set() })
    res.setHeader('Set-Cookie', cookie(req, token, sessionSeconds))
    reply(res, 200, { username: account.username })
  }

  function middleware(req, res, next) {
    const path = req.url.split('?')[0]
    if (!path.startsWith('/api')) { next(); return }
    if (!['GET', 'HEAD'].includes(req.method) && !sameOrigin(req)) {
      reply(res, 403, { detail: '请从平台页面发起请求。' })
      return
    }
    if (path === '/api/session' && req.method === 'GET') {
      reply(res, 200, { username: sessionFor(req) ? account.username : null })
      return
    }
    if (path === '/api/session/login' && req.method === 'POST') {
      void login(req, res).catch(() => {
        if (!res.headersSent && !res.destroyed) reply(res, 500, { detail: '登录暂时不可用，请稍后重试。' })
      })
      return
    }
    if (path === '/api/session/logout' && req.method === 'POST') {
      revoke(cookieValue(req))
      res.setHeader('Set-Cookie', cookie(req, '', 0))
      reply(res, 200, { username: null })
      return
    }
    if (!sessionFor(req)) {
      res.setHeader('X-Platform-Session', 'required')
      reply(res, 401, { detail: '请先登录平台。' })
      return
    }
    next()
  }

  function install(server) {
    account = readAccount()
    enabled = true
    server.middlewares.use(middleware)
    server.httpServer?.once('close', () => { for (const token of sessions.keys()) revoke(token) })
  }

  return {
    plugin: {
      name: 'platform-session',
      configureServer: install,
      configurePreviewServer(server) {
        const indexPath = resolve(server.config.root, server.config.build.outDir, 'index.html')
        // A previously published V1 artifact can still be served on rollback.
        if (readFileSync(indexPath, 'utf8').includes('name="wind-platform-version" content="3"')) install(server)
      },
    },
    proxy: {
      bypass(req, res) {
        if (enabled && !res && (!sameOrigin(req) || !sessionFor(req))) return false
      },
      configure(proxy) {
        proxy.on('proxyReq', request => { if (enabled) request.removeHeader('cookie') })
        proxy.on('proxyReqWs', (request, req, socket) => {
          if (!enabled) return
          request.removeHeader('cookie')
          const session = sessionFor(req)
          if (!session) { socket.destroy(); return }
          session.sockets.add(socket)
          socket.once('close', () => session.sockets.delete(socket))
        })
        proxy.on('proxyRes', (response, req) => {
          if (!enabled) return
          response.headers['cache-control'] = req.url.startsWith('/api/map-tiles/') && response.statusCode < 400
            ? 'private, max-age=604800, immutable' : 'private, no-store'
        })
      },
    },
  }
}

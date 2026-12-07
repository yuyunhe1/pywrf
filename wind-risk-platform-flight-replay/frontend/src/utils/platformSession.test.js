import test from 'node:test'
import assert from 'node:assert/strict'
import { scryptSync } from 'node:crypto'
import { createServer } from 'node:http'
import { createPlatformSession } from '../../scripts/platformSession.mjs'

test('the frontend guards APIs and owner sockets with the same revocable session', async t => {
  const password = 'fixture-password'
  const salt = 'test-salt'
  const session = createPlatformSession({
    account: () => ({ username: 'pilot', salt, digest: scryptSync(password, salt, 32) }),
  })
  let middleware
  const server = createServer((req, res) => middleware(req, res, () => res.end('proxied')))
  session.plugin.configureServer({ httpServer: server, middlewares: { use: fn => { middleware = fn } } })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  t.after(() => server.close())
  const origin = `http://127.0.0.1:${server.address().port}`
  const status = () => fetch(origin + '/api/session').then(r => r.json())
  assert.deepEqual(await status(), { username: null })
  assert.equal((await fetch(origin + '/api/routes')).status, 401)
  assert.equal((await fetch(origin + '/api/routes', { method: 'POST' })).status, 401)

  const login = (input, headers = {}) => fetch(origin + '/api/session/login', {
    method: 'POST', headers: { 'Content-Type': 'application/json', ...headers }, body: JSON.stringify(input),
  })
  assert.equal((await login({ username: 'pilot', password: 'wrong' })).status, 401)
  assert.equal((await login({ username: 'pilot', password }, { Origin: 'https://example.org' })).status, 403)
  const accepted = await login({ username: 'pilot', password }, { 'X-Forwarded-Proto': 'https' })
  assert.equal(accepted.status, 200)
  const setCookie = accepted.headers.get('set-cookie')
  assert.match(setCookie, /; HttpOnly; SameSite=Lax; Max-Age=28800; Secure$/)
  const cookie = setCookie.split(';')[0]
  assert.deepEqual(await fetch(origin + '/api/session', { headers: { cookie } }).then(r => r.json()), { username: 'pilot' })
  assert.equal(await fetch(origin + '/api/routes', { headers: { cookie } }).then(r => r.text()), 'proxied')

  assert.equal(session.proxy.bypass({ headers: {} }), false)
  assert.equal(session.proxy.bypass({ headers: { cookie, origin: 'https://example.org' } }), false)
  assert.equal(session.proxy.bypass({ headers: { cookie, host: new URL(origin).host, origin } }), undefined)
  const logout = await fetch(origin + '/api/session/logout', { method: 'POST', headers: { cookie, Origin: origin } })
  assert.equal(logout.status, 200)
  assert.match(logout.headers.get('set-cookie'), /Max-Age=0/)
  assert.equal((await fetch(origin + '/api/routes', { headers: { cookie } })).status, 401)
  assert.equal(session.proxy.bypass({ headers: { cookie } }), false)
})

const assert = require('node:assert/strict')
const {readFileSync} = require('node:fs')
const {join} = require('node:path')
const test = require('node:test')
const {runInNewContext} = require('node:vm')

function element() {
  const classes = new Set(['btn-light'])
  return {
    disabled: true,
    value: "",
    append() {},
    replaceChildren() {},
    handlers: {},
    classList: {
      add(name) {classes.add(name)},
      remove(name) {classes.delete(name)},
      contains(name) {return classes.has(name)},
      toggle(name, enabled) {enabled ? classes.add(name) : classes.delete(name)}
    },
    addEventListener(name, handler) {this.handlers[name] = handler},
    removeAttribute(name) {delete this[name]}
  }
}

function schedulerScript() {
  const template = readFileSync(join(__dirname, '../web-lambda/templates/fragments/publishing-scheduler-script.html'), 'utf8')
  return template.match(/<script>([\s\S]*?)<\/script>/)[1].replace(/{{.*?}}/g, '"/PROVIDER"')
}

test('a changed Pinterest board keeps the schedule visible with only a cancellation action', async () => {
  const actions = []
  const status = {append: button => actions.push(button.textContent)}
  const label = {}
  const button = {...element(), dataset: {scheduleProvider: 'pinterest'}, querySelector: () => label,
    closest: () => ({querySelector: () => status})}
  const article = {dataset: {articleScheduling: '/schedule'}, querySelectorAll: () => [button]}
  let init
  runInNewContext(schedulerScript(), {
    AbortSignal,
    document: {
      addEventListener: (_event, callback) => {init = callback},
      querySelectorAll: () => [], querySelector: () => article, createElement: element,
    },
    fetch: async () => ({ok: true, json: async () => ({
      accounts: {pinterest: {can_schedule: false, job: {state: 'needs_rebooking'}}},
    })}),
  })
  await init()
  assert.equal(button.hidden, false)
  assert.equal(button.disabled, true)
  assert.equal(label.textContent, 'Reschedule')
  assert.match(status.textContent, /Pinterest board.*cancel.*book again/)
  assert.deepEqual(actions, ['Cancel schedule'])
})

async function captionReview({job, warning, preview = job, saveError} = {}) {
  const scheduled_at = 1800000000000
  const controls = new Map()
  function get(selector) {
    if (!controls.has(selector)) controls.set(selector, {...element(), disabled: false, querySelector: get, focus() {}})
    return controls.get(selector)
  }
  const dialog = get('dialog')
  dialog.showModal = () => {dialog.open = true}
  dialog.close = () => {
    dialog.open = false
    dialog.handlers.close()
  }
  const form = get('form')
  form.elements = {caption: get('caption'), reviewed: get('reviewed')}
  const submit = () => form.handlers.submit({preventDefault() {}})
  const status = get('[data-scheduling-status]')
  const actions = []
  status.append = control => actions.push(control)
  status.prepend = text => {status.textContent = text + status.textContent}
  status.querySelectorAll = () => actions
  get('.article-share-action').dataset = {platformName: 'X'}
  const button = get('button')
  button.dataset = {scheduleProvider: 'x', schedulePublication: '/article/schedule/x'}
  button.closest = () => get('row')
  const article = {dataset: {articleScheduling: '/schedule'}, querySelectorAll: () => [button]}
  const requests = []
  let init
  runInNewContext(schedulerScript(), {
    AbortSignal, AbortController, window: {},
    document: {
      addEventListener: (_event, callback) => {init = callback},
      querySelectorAll: () => [], querySelector: () => article, getElementById: () => dialog,
      createElement: () => ({...element(), disabled: false}),
    },
    $: control => ({
      setButtonLoading() {control.disabled = true},
      clearButtonLoading() {control.disabled = false},
    }),
    fetch: async (url, options) => {
      const {method, body} = options
      requests.push({url, method, body: body && JSON.parse(body)})
      if (url === '/schedule') return {ok: true, json: async () => ({accounts: {x: {can_schedule: true, job}}})}
      if (method === 'GET') return {ok: true, json: async () => ({
        ...preview, scheduled_at, caption: 'Which write wins?', caption_limit: 26, freshness_warning: warning,
      })}
      if (saveError) return {ok: false, json: async () => ({details: saveError})}
      return {ok: true, json: async () => ({state: 'scheduled', job_id: 'job', scheduled_at, editable: true})}
    },
  })
  await init()
  const control = job ? actions.find(item => item.textContent === 'Edit caption') : button
  await control.handlers.click()
  return {dialog, submit, requests, get, status, scheduled_at}
}

test('schedule previews the caption and date before a confirmed booking', async () => {
  const {dialog, submit, requests, get, scheduled_at} = await captionReview({warning: 'Check 2026 references'})
  assert.equal(dialog.open, true)
  assert.equal(get('caption').value, 'Which write wins?')
  assert.equal(get('span').textContent, 'Check 2026 references')
  assert.deepEqual(requests.map(r => r.method), ['GET', 'GET'])
  get('reviewed').checked = true
  get('caption').value = 'Two writes. One slot.'
  get('caption').handlers.input()
  await submit()
  assert.equal(requests.length, 2)
  assert.equal(get('reviewed').checked, false)
  get('reviewed').checked = true
  await submit()
  assert.deepEqual(requests[2], {url: '/article/schedule/x', method: 'POST',
    body: {scheduled_at, caption: 'Two writes. One slot.', date_reviewed: true}})
  assert.equal(dialog.open, false)
})

test('a booked diagram is visible but remains server-owned during edits', async () => {
  const creative = {format: 'diagram', campaign: 'x-diagram-012345abcdef',
    images: ['https://cdn.example/diagram.jpg'], alt_text: ['Two concurrent writes']}
  const job = {job_id: 'job', state: 'scheduled', editable: true, caption_version: 'v',
    scheduled_at: 1800000000000, creative}
  const {get, submit, requests} = await captionReview({job})
  assert.equal(get('[data-schedule-creative]').hidden, false)
  assert.equal(get('summary').textContent, 'Post diagram')
  assert.equal(get('[data-schedule-query]').textContent, '?sdp=' + creative.campaign)
  await submit()
  assert.equal(requests[2].method, 'PATCH')
  assert.equal('creative' in requests[2].body, false)
})

test('editing preserves the booking and checks the version before replacing its caption', async () => {
  const job = {job_id: 'job', state: 'scheduled', editable: true, caption_version: 'version', scheduled_at: 1800000000000}
  const {dialog, submit, requests, get, status, scheduled_at} = await captionReview({job})
  get('caption').value = 'https://example.test'
  await submit()
  get('caption').value = '界'.repeat(14)
  get('caption').handlers.input()
  assert.equal(get('#schedule-count').textContent, '28 / 26')
  await submit()
  assert.equal(requests.length, 2)
  get('caption').value = 'Keep the existing slot.'
  await submit()
  assert.deepEqual(requests[2], {url: '/article/schedule/x', method: 'PATCH',
    body: {scheduled_at, caption: 'Keep the existing slot.', job_id: 'job', caption_version: 'version'}})
  assert.match(status.textContent, /Caption saved/)
  assert.equal(dialog.open, false)
})

test('a stale preview never books a second job, and a server date warning retains the draft', async () => {
  const job = {job_id: 'job', state: 'scheduled', editable: true, scheduled_at: 1800000000000}
  const stale = await captionReview({job, preview: null})
  assert.equal(stale.requests.length, 2)
  assert.equal(stale.dialog.open, undefined)
  assert.match(stale.status.textContent, /schedule changed/)
  const {dialog, submit, get} = await captionReview({saveError: {freshness_warning: 'Review this date'}})
  get('caption').value = 'Year in review 2026'
  await submit()
  assert.equal(dialog.open, true)
  assert.equal(get('caption').value, 'Year in review 2026')
  assert.equal(get('span').textContent, 'Review this date')
  assert.equal(get('reviewed').checked, false)
})

for (const provider of ['telegram', 'threads', 'linkedin', 'pinterest']) {
  for (const connected of [false, true]) {
    test(`${provider} ${connected ? "connected" : "disconnected"} style survives errors and follows disconnects`, async () => {
      const template = readFileSync(join(__dirname, `../web-lambda/templates/fragments/${provider}-integration.html`), 'utf8')
      const script = template.match(/<script>([\s\S]*?)<\/script>/)[1]
        .replace(/{{[\s\S]*?}}/g, value => value.includes('pinterest-boards') ? '"https://api.example/boards"' : '"https://api.example/connection"')
      const elements = new Map()
      const getElementById = id => {
        if (!elements.has(id)) elements.set(id, element())
        return elements.get(id)
      }
      let failDisconnect = true
      let currentConnected = connected
      let failStatus = false
      let onFocus
      runInNewContext(script, {
        document: {getElementById, createElement: () => element(), addEventListener(event, handler) {handler()}},
        window: {location: {href: 'https://example/profile'}, addEventListener(event, handler) {if (event === 'focus') onFocus = handler}},
        URL, AbortSignal, setTimeout, clearTimeout,
        fetch: async (url, options) => ({
          ok: options.method === 'DELETE' ? !failDisconnect : !failStatus,
          json: async () => url.endsWith('/boards') ? {boards: [{id: '123', name: 'Example board'}], board_id: '123'}
            : options.method === 'PATCH' ? {saved: true, board_id: JSON.parse(options.body).board_id}
            : options.method === 'DELETE'
            ? {details: 'Disconnect failed'}
            : {configured: true, connected: currentConnected, pending: !currentConnected, username: 'owner', channel_title: 'Channel'}
        })
      })
      await new Promise(resolve => setImmediate(resolve))
      const visibility = [getElementById(`${provider}_show_on_user_page`), getElementById(`${provider}_show_on_articles_pages`)]
      if (provider !== "linkedin") visibility.forEach(input => assert.equal(input.disabled, !connected))
      // Keep unsaved checkbox drafts while connection requests fail.
      visibility[0].checked = true
      const connect = getElementById(`${provider}-connect`)
      assert.equal(connect.classList.contains('btn-dark'), connected)
      assert.equal(connect.classList.contains('btn-light'), !connected)
      assert.equal(connect.disabled, false)
      if (connected) {
        const disconnect = getElementById(`${provider}-disconnect`)
        await disconnect.handlers.click()
        assert.equal(connect.classList.contains('btn-dark'), true)
        if (provider !== "linkedin") visibility.forEach(input => assert.equal(input.disabled, false))
        assert.equal(visibility[0].checked, true)
        assert.equal(connect.classList.contains('btn-light'), false)
        failDisconnect = false
        await disconnect.handlers.click()
        assert.equal(connect.classList.contains('btn-dark'), false)
        assert.equal(connect.classList.contains('btn-light'), true)
        if (provider !== "linkedin") visibility.forEach(input => assert.equal(input.disabled, true))
        assert.equal(visibility[0].checked, true)
      }
      if (provider === 'telegram') {
        failStatus = true
        onFocus()
        await new Promise(resolve => setImmediate(resolve))
        if (provider !== "linkedin") visibility.forEach(input => assert.equal(input.disabled, true))
        assert.equal(visibility[0].checked, true)
        failStatus = false
        currentConnected = true
        onFocus()
        await new Promise(resolve => setImmediate(resolve))
        if (provider !== "linkedin") visibility.forEach(input => assert.equal(input.disabled, false))
        currentConnected = false
        onFocus()
        await new Promise(resolve => setImmediate(resolve))
        if (provider !== "linkedin") visibility.forEach(input => assert.equal(input.disabled, true))
      }
    })
  }
}

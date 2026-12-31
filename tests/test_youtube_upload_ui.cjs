const assert = require('node:assert/strict')
const {readFileSync} = require('node:fs')
const {join} = require('node:path')
const test = require('node:test')
const {runInNewContext} = require('node:vm')

const fragment = readFileSync(join(__dirname, '../web-lambda/templates/fragments/youtube-upload.html'), 'utf8')
const script = fragment.match(/<script>([\s\S]*?)<\/script>/)[1]
const channel = {connected: true, channel_id: 'UC' + 'a'.repeat(22), handle: '@project', upload_enabled: true}
const review = {title: 'Design example', description: '', privacy: 'private', audience: 'no'}

async function page(connection, jobs = []) {
  const elements = {}
  const element = id => elements[id] ??= {addEventListener(event, fn) {this[event] = fn}}
  const file = {name: 'design.mp4', size: 1024}
  const requests = []
  const transfers = []
  const form = element('youtube-upload-form')
  form.action = 'https://api.example/upload'
  form.dataset = {stage: 'https://api.example/stage'}
  form.elements = {video: {files: [file]}}
  form.reset = () => {}
  form.querySelector = () => element('fieldset')
  let submit, poll
  runInNewContext(script, {
    URL, TextEncoder, AbortSignal,
    setTimeout(fn) {poll = fn}, clearTimeout() {poll = null},
    window: {addEventListener() {}},
    document: {getElementById: element, addEventListener(_event, fn) {fn()}},
    handleFormSubmit(_selector, _url, options) {submit = options},
    FormData: class {
      fields = []
      append(key, value) {this.fields.push([key, value])}
    },
    XMLHttpRequest: class {
      upload = {}
      open(method, url) {assert.equal(method, 'POST'); assert.equal(url, 'https://private.s3.us-west-2.amazonaws.com/')}
      send(body) {transfers.push(body.fields); this.status = 204; this.onload()}
    },
    fetch: async (url, options) => {
      requests.push({url: String(url), method: options.method || 'GET', body: options.body})
      const data = options.method === 'POST'
        ? {url: 'https://private.s3.us-west-2.amazonaws.com/', fields: {key: 'object'}, upload_id: 'job'}
        : jobs.shift()
      return {ok: Boolean(data), json: async () => data}
    }
  })
  element('project-youtube')['youtube-connection']({detail: connection})
  await new Promise(resolve => setImmediate(resolve))
  return {element, submit, requests, file, transfers, poll: () => poll()}
}

test('a read-only connection requires reconnecting and cannot stage a video', async () => {
  const {element, submit, requests} = await page({...channel, upload_enabled: false})
  assert.equal(element('youtube-uploads').hidden, true)
  assert.equal(element('youtube-reconnect').hidden, false)
  await assert.rejects(submit.prepareData(review))
  assert.equal(requests.length, 0)
})

test('a reviewed MP4 goes to private storage and a lost response only triggers status reads', async () => {
  const job = {upload_id: 'job', title: 'Design example'}
  const {element, submit, requests, file, transfers, poll} = await page(channel, [
    {}, {...job, status: 'uploading', bytes_sent: 512, size: 1024}, {...job, status: 'complete', video_id: '123456789ab'}
  ])
  element('youtube-upload-options').open = true
  await assert.rejects(submit.prepareData({...review, audience: ''}))
  await assert.rejects(submit.prepareData({...review, description: 'é'.repeat(2501)}))
  const data = await submit.prepareData(review)
  assert.deepEqual(JSON.parse(JSON.stringify(data)), {
    title: review.title, description: '', privacy: 'private', made_for_kids: false, upload_id: 'job'
  })
  assert.deepEqual(JSON.parse(requests[1].body), {size: file.size, channel_id: channel.channel_id})
  assert.deepEqual(transfers, [[['key', 'object'], ['file', file]]])
  await submit.onError({status: 0})
  submit.onFinally()
  assert.match(element('youtube-upload-status').textContent, /50%/)
  assert.equal(element('youtube-upload-options').hidden, true)
  await poll()
  assert.equal(element('youtube-upload-link').href, 'https://www.youtube.com/watch?v=123456789ab')
  assert.deepEqual(requests.map(r => r.method), ['GET', 'POST', 'GET', 'GET'])
  assert.equal(requests[2].url, 'https://api.example/upload?upload_id=job')
})

test('reloading an uncertain job requires a Studio check before starting a new one', async () => {
  const {element, submit, requests} = await page(channel, [{upload_id: 'job', status: 'unknown'}])
  assert.equal(element('youtube-upload-options').hidden, true)
  assert.equal(element('youtube-check').hidden, false)
  assert.match(element('youtube-upload-link').href, /^https:\/\/studio\.youtube\.com\/channel\//)
  await assert.rejects(submit.prepareData(review))
  assert.equal(requests.length, 1)
  element('youtube-new').click()
  assert.equal(element('youtube-upload-options').hidden, false)
})

test('a status read racing submission allows explicit retry only with the original staged ID', async () => {
  const {element, submit, transfers, requests} = await page(channel, [{}, {upload_id: 'job', status: 'staged'}])
  element('youtube-upload-options').open = true
  const first = await submit.prepareData(review)
  await submit.onError({status: 502})
  submit.onFinally()
  assert.equal(element('youtube-check').hidden, false)
  const second = await submit.prepareData(review)
  assert.equal(first.upload_id, second.upload_id)
  assert.equal(transfers.length, 1)
  assert.deepEqual(requests.map(r => r.method), ['GET', 'POST', 'GET'])
})

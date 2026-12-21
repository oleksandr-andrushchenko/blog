const assert = require('node:assert/strict')
const {readFileSync} = require('node:fs')
const {join} = require('node:path')
const test = require('node:test')
const {runInNewContext} = require('node:vm')

function inlineScript(name) {
  const html = readFileSync(join(__dirname, '../web-lambda/templates/fragments', name + '.html'), 'utf8')
  return html.split('<script>')[1].split('</script>')[0]
}

function consentPage(saved, blocked = false) {
  // Exercise both providers. The rendering tests cover the template branches independently.
  const source = inlineScript('analytics-consent').replace(/{%.*?%}/g, '')
    .replace('{{ analytics_id | tojson }}', '"G-EXAMPLE"').replace('{{ clarity_id | tojson }}', '"example"')
  const scripts = [], idle = [], listeners = {}, elements = {}
  const window = {
    addEventListener: (name, handler) => { listeners[name] = handler },
    requestIdleCallback: callback => idle.push(callback)
  }
  const document = {
    head: {append: script => scripts.push(script)},
    createElement: () => ({}),
    documentElement: {classList: {toggle() {}}},
    getElementById: id => elements[id] ||= {
      setAttribute() {}, focus() {}, addEventListener(name, handler) { this[name] = handler }
    }
  }
  const storage = new Map([['cookiesAccepted', 'true'], ['analyticsConsent', saved]])
  const localStorage = blocked ? {
    getItem() { throw new Error('Storage unavailable') },
    setItem() { throw new Error('Storage unavailable') }
  } : {getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value)}
  runInNewContext(source, {window, document, localStorage, location: {origin: 'https://example.com', pathname: '/'}})
  return {scripts, window, idle, elements, listeners, storage}
}

test('old dismissal does not grant analytics and withdrawing cancels idle recording', () => {
  const {scripts, idle, elements, window, storage} = consentPage()
  assert.equal(scripts.length, 0)
  assert.equal(elements['cookie-alert'].hidden, false)
  elements['accept-cookies'].click()
  assert.equal(scripts.length, 1)
  assert.equal(scripts[0].fetchPriority, 'low')
  assert.equal(storage.get('analyticsConsent'), 'allow:ga:clarity')
  elements['analytics-settings'].click()
  elements['decline-cookies'].click()
  idle.shift()()
  assert.equal(window['ga-disable-G-EXAMPLE'], true)
  assert.equal(scripts.length, 1)
  assert.equal(storage.get('analyticsConsent'), 'deny')
})

test('saved choices match the service set and other tabs can revoke consent', () => {
  assert.equal(consentPage('allow:ga').scripts.length, 0)
  assert.equal(consentPage('deny').scripts.length, 0)
  const {scripts, idle, window, listeners} = consentPage('allow:ga:clarity')
  idle.shift()()
  assert.equal(scripts.length, 2)
  assert.equal(window.clarity.q[0][1].analytics_Storage, 'granted')
  listeners.storage({key: 'analyticsConsent', newValue: 'deny'})
  assert.equal(window.clarity.q[1][1].analytics_Storage, 'denied')
  assert.equal(window['ga-disable-G-EXAMPLE'], true)
  listeners.storage({key: 'analyticsConsent', newValue: 'allow:ga:clarity'})
  assert.equal(scripts.length, 2)
  assert.equal(window.dataLayer.filter(entry => entry[0] === 'config').length, 1)
})

test('AdSense waits for a nearby visible slot and disconnects after requesting it', () => {
  const scripts = [], window = {}
  const slot = {dataset: {adClient: 'ca-pub-1234567890123456'}, offsetWidth: 0}
  const document = {currentScript: {previousElementSibling: slot}, createElement: () => ({}),
    head: {append: script => scripts.push(script)}}
  let notify, disconnected = false
  window.IntersectionObserver = class {
    constructor(callback) { notify = isIntersecting => callback([{isIntersecting}]) }
    observe(element) { assert.equal(element, slot) }
    disconnect() { disconnected = true }
  }
  runInNewContext(inlineScript('display-ad'), {window, document, IntersectionObserver: window.IntersectionObserver})
  notify(true)
  slot.offsetWidth = 800
  notify(false)
  assert.equal(scripts.length, 0)
  notify(true)
  assert.equal(disconnected, true)
  assert.equal(scripts.length, 1)
  assert.equal(scripts[0].crossOrigin, 'anonymous')
  assert.equal(window.adsbygoogle.length, 1)
})

test('blocked storage still allows a choice for this page', () => {
  const {scripts, elements} = consentPage(undefined, true)
  assert.equal(scripts.length, 0)
  elements['accept-cookies'].click()
  assert.equal(elements['cookie-alert'].hidden, true)
  assert.equal(scripts.length, 1)
})

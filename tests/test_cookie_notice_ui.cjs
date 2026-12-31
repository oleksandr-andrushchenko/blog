const assert = require('node:assert/strict')
const {readFileSync} = require('node:fs')
const {join} = require('node:path')
const test = require('node:test')
const {runInNewContext} = require('node:vm')

function inlineScript(name) {
  const html = readFileSync(join(__dirname, '../web-lambda/templates/fragments', name + '.html'), 'utf8')
  return html.split('<script>')[1].split('</script>')[0]
}

function consentPage(saved, {gpc = false, blocked = false, advertising, search = ''} = {}) {
  // Exercise both providers. The rendering tests cover the template branches independently.
  const source = inlineScript('analytics-consent').replace(/{%.*?%}/g, '')
    .replace('{{ analytics_id | tojson }}', '"G-EXAMPLE"').replace('{{ clarity_id | tojson }}', '"example"')
  const scripts = [], idle = [], listeners = {}, elements = {}
  const window = {
    addEventListener: (name, handler) => { listeners[name] = handler },
    navigator: {globalPrivacyControl: gpc},
    dispatchEvent() {},
    requestIdleCallback: callback => idle.push(callback)
  }
  const document = {
    referrer: 'https://example.com/articles?filter=example#results',
    head: {append: script => scripts.push(script)},
    createElement: () => ({}),
    documentElement: {classList: {toggle() {}}},
    getElementById: id => elements[id] ||= {
      hasAttribute: () => false, setAttribute() {}, focus() {}, addEventListener(name, handler) { this[name] = handler }
    }
  }
  const storage = new Map([['cookiesAccepted', 'true'], ['analyticsConsent', saved], ['advertisingConsent', advertising]])
  const localStorage = blocked ? {
    getItem() { throw new Error('Storage unavailable') },
    setItem() { throw new Error('Storage unavailable') }
  } : {getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value)}
  runInNewContext(source, {window, document, localStorage, Event, URLSearchParams,
    location: {origin: 'https://example.com', pathname: '/', search}})
  return {scripts, window, idle, elements, listeners, storage}
}

test('social attribution passes only the public post code and respects visit consent', () => {
  const code = 'facebook-page-diagram-1a2b3c4d5e6f'
  const search = '?token=secret&sdp=' + code + '&utm_source=private'
  const {window} = consentPage(undefined, {search})
  const config = window.dataLayer.find(entry => entry[0] === 'config')[2]
  assert.equal(config.page_location, 'https://example.com/')
  assert.equal(config.campaign_source, 'facebook-page')
  assert.equal(config.campaign_medium, 'social')
  assert.equal(config.campaign_name, 'design_pilot')
  assert.equal(config.campaign_content, code)
  assert.doesNotMatch(JSON.stringify(window.dataLayer), /secret|private|\?sdp/)
  assert.equal(window.dataLayer.some(entry => entry[0] === 'consent'), false)
  for (const {window} of [consentPage('deny', {search}), consentPage('allow:ga:clarity', {gpc: true, search}),
                          consentPage('allow:ga:clarity:recordings', {search})]) {
    assert.equal(window.dataLayer.some(entry => entry[0] === 'config'), false)
  }
})

test('unknown, ambiguous and malformed campaign data leave the analytics URL clean', () => {
  for (const search of ['?utm_source=private', '?sdp=instagram-carousel-alice%40example.org',
    '?sdp=x-standard-0123456789ab&sdp=x-standard-0123456789ab', '?sdp=pinterest-diagram-0123456789ab',
    '?sdp=threads-custom-0123456789ab', '?sdp=x-standard-0123456789ab%0A']) {
    const {window} = consentPage(undefined, {search})
    const config = window.dataLayer.find(entry => entry[0] === 'config')[2]
    assert.equal(config.page_location, 'https://example.com/')
    assert.equal(config.campaign_content, undefined)
    assert.equal(config.campaign_source, undefined)
  }
})

test('automatic loading sends no affirmative grant and rejecting ads leaves analytics alone', () => {
  const {scripts, idle, elements, window, storage} = consentPage()
  assert.equal(scripts.length, 1)
  assert.equal(window.dataLayer.some(entry => entry[0] === 'consent'), false)
  assert.equal(window.dataLayer.find(entry => entry[0] === 'config')[2].page_referrer, 'https://example.com/articles')
  assert.equal(window.sysdesproAdsAllowed, false)
  elements['reject-advertising'].click()
  assert.equal(storage.get('advertisingConsent'), 'deny')
  assert.equal(storage.get('analyticsConsent'), undefined)
  assert.equal(elements['cookie-alert'].hidden, true)
  idle.shift()()
  assert.equal(scripts.length, 2)
  assert.equal(window.clarity.q, undefined)
  assert.equal(window['ga-disable-G-EXAMPLE'], false)
})

test('Global Privacy Control overrides grants and prevents idle recording', () => {
  const {scripts, idle, window, elements} = consentPage('allow:ga:clarity', {gpc: true, advertising: 'allow'})
  assert.equal(scripts.length, 0)
  assert.equal(idle.length, 0)
  assert.equal(window.sysdesproAdsAllowed, false)
  assert.equal(elements['accept-cookies'].disabled, true)
})

test('custom preferences keep visits independent from recording and ads', () => {
  const {elements, idle, scripts, storage, window} = consentPage()
  elements['customize-cookies'].click()
  elements['cookie-clarity'].checked = false
  elements['customize-cookies'].click()
  idle.shift()()
  assert.equal(scripts.length, 1)
  assert.equal(window.sysdesproAdsAllowed, false)
  assert.equal(consentPage(storage.get('analyticsConsent')).idle.length, 0)
})

test('recordings and ads can be enabled with visit analytics off', () => {
  const {scripts, idle, window, elements} = consentPage('allow:ga:clarity:recordings', {advertising: 'allow'})
  assert.equal(elements['cookie-alert'].hidden, true)
  assert.equal(window.sysdesproAdsAllowed, true)
  assert.equal(scripts.length, 0)
  idle.shift()()
  assert.equal(scripts.length, 1)
  assert.match(scripts[0].src, /clarity\.ms/)
})

test('accepting does not duplicate analytics and withdrawing cancels idle recording', () => {
  const {scripts, idle, elements, window, storage} = consentPage()
  assert.equal(scripts.length, 1)
  assert.equal(elements['cookie-alert'].hidden, false)
  elements['accept-cookies'].click()
  assert.equal(scripts.length, 1)
  assert.equal(scripts[0].fetchPriority, 'low')
  assert.equal(storage.get('analyticsConsent'), 'allow:ga:clarity')
  assert.equal(window.sysdesproAdsAllowed, true)
  elements['analytics-settings'].click()
  elements['decline-cookies'].click()
  idle.shift()()
  assert.equal(window['ga-disable-G-EXAMPLE'], true)
  assert.equal(scripts.length, 1)
  assert.equal(storage.get('analyticsConsent'), 'deny')
  assert.equal(window.sysdesproAdsAllowed, false)
})

test('saved choices match the service set and other tabs can revoke consent', () => {
  assert.equal(consentPage('allow:ga').scripts.length, 0)
  assert.equal(consentPage('deny').scripts.length, 0)
  const {scripts, idle, window, listeners, storage} = consentPage('allow:ga:clarity')
  idle.shift()()
  assert.equal(scripts.length, 2)
  assert.equal(window.clarity.q[0][1].analytics_Storage, 'granted')
  storage.set('analyticsConsent', 'deny')
  listeners.storage({key: 'analyticsConsent', newValue: 'deny'})
  assert.equal(window.clarity.q[1][1].analytics_Storage, 'denied')
  assert.equal(window['ga-disable-G-EXAMPLE'], true)
  storage.set('analyticsConsent', 'allow:ga:clarity')
  listeners.storage({key: 'analyticsConsent', newValue: 'allow:ga:clarity'})
  assert.equal(scripts.length, 2)
  assert.equal(window.dataLayer.filter(entry => entry[0] === 'config').length, 1)
})

test('AdSense requires a nearby visible slot and permission, and clears the slot on withdrawal', () => {
  const scripts = [], listeners = {}
  const window = {addEventListener: (name, handler) => { listeners[name] = handler }}
  const slot = {dataset: {adClient: 'ca-pub-1234567890123456'}, offsetWidth: 0, replaceChildren() { this.cleared = true }}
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
  assert.equal(scripts.length, 0)
  window.sysdesproAdsAllowed = true
  listeners['sysdespro-ad-preference']()
  listeners['sysdespro-ad-preference']()
  assert.equal(scripts.length, 1)
  assert.equal(scripts[0].crossOrigin, 'anonymous')
  assert.equal(window.adsbygoogle.length, 1)
  window.sysdesproAdsAllowed = false
  listeners['sysdespro-ad-preference']()
  assert.equal(slot.hidden, true)
  assert.equal(slot.cleared, true)
})

test('blocked storage still allows a choice for this page', () => {
  const {scripts, elements} = consentPage(undefined, {blocked: true})
  assert.equal(scripts.length, 0)
  elements['accept-cookies'].click()
  assert.equal(elements['cookie-alert'].hidden, true)
  assert.equal(scripts.length, 1)
  elements['analytics-settings'].click()
  assert.equal(elements['cookie-ga'].checked, true)
  assert.equal(elements['cookie-clarity'].checked, true)
  assert.equal(elements['cookie-ads'].checked, true)
})

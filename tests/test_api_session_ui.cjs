const assert = require("node:assert/strict")
const {readFileSync} = require("node:fs")
const {join} = require("node:path")
const test = require("node:test")
const {runInNewContext} = require("node:vm")

const source = readFileSync(join(__dirname, "../static/scripts.js"), "utf8")
const setupScript = source.slice(0, source.indexOf("function formatUrl("))
const api = "https://api.example.com"

function setup(signedIn = true) {
  let reloads = 0
  let prefilter
  const page = {
    URL,
    CONFIG: {current_user: signedIn ? {id: "reader"} : null, api_base_url: api},
    location: {href: "https://example.com/articles?sort=latest", reload() {reloads++}},
    fetch: async (url, {status}) => ({url, status}),
    $: {ajaxSetup() {}, ajaxPrefilter(handler) {prefilter = handler}}
  }
  page.window = page
  runInNewContext(setupScript, page)
  const ajaxFailure = (url, status) => {
    let fail
    prefilter?.({url}, {}, {status, fail(handler) {fail = handler}})
    fail?.()
  }
  return {fetch: page.fetch, ajaxFailure, reloads: () => reloads}
}

test("a signed-in notification 401 reloads once even if other API requests fail", async () => {
  const page = setup()
  const response = await page.fetch(api + "/notifications/status", {status: 401})
  assert.equal(response.status, 401)
  assert.equal(page.reloads(), 1)
  page.ajaxFailure(api + "/articles", 401)
  assert.equal(page.reloads(), 1)
})

test("jQuery API failures reload only for a signed-in 401", async () => {
  const page = setup()
  for (const [url, status] of [[api, 403], [api, 500], [api + ".other.example", 401]]) {
    await page.fetch(url, {status})
    page.ajaxFailure(url, status)
  }
  assert.equal(page.reloads(), 0)
  page.ajaxFailure(api + "/articles", 401)
  assert.equal(page.reloads(), 1)

  const guest = setup(false)
  await guest.fetch(api + "/login", {status: 401})
  guest.ajaxFailure(api + "/login", 401)
  assert.equal(guest.reloads(), 0)
})

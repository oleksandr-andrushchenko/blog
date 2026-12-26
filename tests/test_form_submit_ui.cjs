const assert = require("node:assert/strict")
const {readFileSync} = require("node:fs")
const {join} = require("node:path")
const test = require("node:test")
const {runInNewContext} = require("node:vm")
const {installFormSubmit} = require("./form_ui_harness.cjs")
const flush = () => new Promise(resolve => setImmediate(resolve))
const reply = (body = {}, status = 200) => ({ok: status < 400, status, json: async () => body})

function setup({fields = [{name: "text", value: "A message", required: true}], options = {}, handler, JustValidate} = {}) {
  const button = {disabled: false}
  const form = {listeners: {}, querySelector: () => button,
    addEventListener(event, callback) {this.listeners[event] = callback}}
  const requests = []
  const context = {window: {JustValidate}, document: {}, fetch: async (url, settings) => {
    const request = {url, ...settings, data: JSON.parse(settings.body)}
    requests.push(request)
    return handler ? handler(request) : reply()
  }}
  installFormSubmit(context, [{selector: "#form", form, fields}])
  const validator = context.handleFormSubmit("#form", options.url || "/messages/peer", options)
  return {form, fields, button, requests, validator, submit: () => form.listeners.submit({preventDefault() {}})}
}

test("sitemap requests distinguish missing confirmation from acceptance and rejection without retrying", async () => {
  const page = readFileSync(join(__dirname, "../web-lambda/templates/utils.html"), "utf8")
  const source = page.split('id="generate-sitemap-form"')[1].match(/<script>([\s\S]*?)<\/script>/)[1]
  const result = {hidden: true}
  let options
  runInNewContext(source.replace(/\{\{.*?\}\}/, '"/generate-sitemap"'), {
    document: {
      addEventListener: (_event, init) => init(),
      getElementById: id => id === "sitemap-result" ? result : null,
    },
    handleFormSubmit: (_selector, url, callbacks) => {options = {url, ...callbacks}},
  })
  const responses = [
    {...reply({}, 0), ok: false}, reply({}, 504), {...reply({}, 202), ok: false},
    reply({status: "accepted"}, 202), reply({}, 401), reply({details: "Permission denied"}, 403),
  ]
  const app = setup({fields: [], options, handler: () => responses.shift()})
  for (let attempt = 1; attempt <= 3; attempt++) {
    await app.submit()
    assert.equal(app.requests.length, attempt)
    assert.match(app.form.statusDiv.textContent, /couldn’t confirm.*check the sitemap before trying again/)
    assert.equal(result.hidden, false)
  }
  await app.submit()
  assert.match(app.form.statusDiv.innerHTML, /Request accepted/)
  assert.equal(result.hidden, false)
  await app.submit()
  assert.match(app.form.statusDiv.textContent, /logged in/)
  assert.equal(result.hidden, true)
  await app.submit()
  assert.match(app.form.statusDiv.textContent, /Permission denied/)
  assert.equal(result.hidden, true)
  assert.equal(app.requests.length, 6)
})

test("missing validation library sends values to API and shows its errors without native validation", async () => {
  const field = {name: "text", value: "x".repeat(5001), attrs: {maxlength: "5000"},
    reportValidity() {assert.fail("Never open native validation")}}
  const app = setup({fields: [field], handler: () => reply({details: {text: "Use a shorter message"}}, 422)})
  await app.submit()
  assert.equal(app.form.noValidate, true)
  assert.equal(app.requests.length, 1)
  assert.equal(field.nextElementSibling.textContent, "Use a shorter message")
  assert.equal(app.button.disabled, false)
})

class ValidationStub {
  constructor() {this.fields = {}}
  addField(selector, rules) {this.fields[selector] = rules}
  onSuccess(callback) {this.success = callback}
  refresh() {}
}

test("explicit rules go to JustValidate and its success callback submits the form", async () => {
  const rules = [{rule: "required"}, {rule: "maxLength", value: 5000}]
  const app = setup({JustValidate: ValidationStub, options: {rules: {text: rules}}})
  assert.equal(app.validator.fields['[name="text"]'], rules)
  assert.equal(app.requests.length, 0)
  await app.validator.success()
  assert.equal(app.requests.length, 1)
})

test("duplicate submissions share one in-flight request and async success finishes before the lifecycle settles", async () => {
  let finish
  const calls = []
  const app = setup({handler: () => new Promise(resolve => {finish = resolve}), options: {
    onSuccess: async () => {await flush(); calls.push("success")},
    onFinally: () => calls.push("finally"),
  }})
  const first = app.submit()
  const second = app.submit()
  await flush()
  assert.equal(app.requests.length, 1)
  assert.equal(app.button.disabled, true)
  finish(reply())
  await Promise.all([first, second])
  assert.deepEqual(calls, ["success", "finally"])
  assert.equal(app.button.disabled, false)
})

test("preparation failures preserve the draft, restore controls, and display error text safely", async () => {
  const text = '<img src=x onerror="alert(1)">'
  let observed
  const app = setup({options: {
    prepareData: () => {throw new Error(text)}, onError: error => {observed = error.message},
  }})
  await app.submit()
  assert.equal(app.requests.length, 0)
  assert.equal(app.button.disabled, false)
  assert.equal(app.fields[0].value, "A message")
  assert.equal(observed, text)
  assert.ok(app.form.statusDiv.textContent.includes(text))
  assert.equal(app.form.statusDiv.innerHTML, "")
})

test("server field errors stay inline and reach page lifecycle hooks with their status", async () => {
  let status
  const app = setup({handler: () => reply({details: {text: "Use a shorter message"}}, 422),
    options: {onError: error => {status = error.status}}})
  await app.submit()
  assert.equal(status, 422)
  assert.ok(app.fields[0].classList.contains("is-invalid"))
  assert.equal(app.fields[0].nextElementSibling.textContent, "Use a shorter message")
  assert.equal(app.fields[0].value, "A message")
})

test("dynamic URLs and prepared payloads preserve input values when reset is disabled", async () => {
  let destination = "/old"
  const app = setup({options: {
    url: () => destination, resetOnSuccess: false, successMessage: "",
    prepareData: data => ({body: data.text}), beforeSubmit: () => {destination = "/current"},
    onFinally: () => {app.button.disabled = true},
  }})
  app.fields[0].value = "A new draft"
  await app.submit()
  assert.equal(app.requests[0].url, "/current")
  assert.deepEqual(app.requests[0].data, {body: "A new draft"})
  assert.equal(app.fields[0].value, "A new draft")
  assert.equal(app.button.disabled, true)
})

test("a cancelled pre-submit hook sends nothing and does not show a false failure", async () => {
  const app = setup({options: {beforeSubmit: () => false}})
  await app.submit()
  assert.equal(app.requests.length, 0)
  assert.ok(app.form.statusDiv.className.includes("d-none"))
  assert.equal(app.button.disabled, false)
})

test("article form constraints allow content above 10000 characters and agree with the API limit", async () => {
  const template = readFileSync(join(__dirname, "../web-lambda/templates/fragments/article-form.html"), "utf8")
  const textarea = template.match(/<textarea[^>]*id="content"[^>]*>/)[0]
  assert.doesNotMatch(textarea, /\b(?:required|minlength|maxlength)\b/)
  const contentRules = template.match(/content: (\[[^\n]+\])/)[1]
  const rules = runInNewContext(contentRules)
  assert.equal(rules.find(rule => rule.rule === "minLength").value, 5000)
  assert.equal(rules.find(rule => rule.rule === "maxLength").value, 100000)
  const content = "<p>" + "a".repeat(12000) + "</p>"
  const app = setup({fields: [{name: "content", value: content, attrs: {maxlength: "10000"}}]})
  await app.submit()
  assert.equal(app.requests.length, 1)
  assert.equal(app.requests[0].data.content, content)
})

test("topic serialization still sends an array when the validation library is unavailable", async () => {
  const app = setup({fields: [{name: 'topics', value: '[{"value":" systems "},{"value":"design"}]'}],
    options: {rules: {topics: [{rule: 'topics', minCnt: 1, maxCnt: 3, minLen: 2, maxLen: 40}]}}})
  await app.submit()
  assert.deepEqual(app.requests[0].data.topics, ['systems', 'design'])
})

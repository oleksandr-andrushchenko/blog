// Send the auth cookie with cross-origin API requests (localhost:5000 -> localhost:5002).
$.ajaxSetup({
  xhrFields: {withCredentials: true}
})

function formatUrl(template, params = {}) {
  return template.replace(/(?:\{|%7B)(\w+)(?:\}|%7D)/gi, (match, key) =>
    Object.hasOwn(params, key)
      ? encodeURIComponent(String(params[key]))
      : match
  );
}

const ajaxResponse = options => new Promise(resolve => {
  let request
  const finish = (ok, data, xhr) => resolve({
    ok,
    status: xhr.status,
    json: async () => data ?? {},
    text: async () => typeof data === "string" ? data : JSON.stringify(data ?? {})
  })
  request = $.ajax(options).done((data, _textStatus, xhr) => finish(true, data, xhr))
    .fail(xhr => finish(false, xhr.responseJSON ?? xhr.responseText, xhr))
  if (options.signal) options.signal.addEventListener("abort", () => request.abort(), {once: true})
})
const toKebabCase = str => String(str || "").trim().toLowerCase().replace(/[^\w\s-]/g, "").replace(/\s+/g, "-")

function useImageFallback(image) {
  if (!(image instanceof HTMLImageElement) || !image.dataset.fallbackSrc) return

  const fallbackSrc = image.dataset.fallbackSrc
  delete image.dataset.fallbackSrc
  image.parentElement?.querySelector("source[type='image/webp']")?.remove()
  image.removeAttribute("srcset")
  image.removeAttribute("sizes")
  image.src = fallbackSrc
}

// Image errors do not bubble, so listen during capture. The initial scan also
// recovers images that failed before this deferred script started executing.
window.addEventListener("error", event => useImageFallback(event.target), true)
document.querySelectorAll("img[data-fallback-src]").forEach(image => {
  if (image.complete && image.naturalWidth === 0) useImageFallback(image)
})

// Own initialization: data-masonry-options avoids the library's data-masonry
// auto-init creating a second instance after DOMContentLoaded.
const masonryContainers = new WeakMap()

function observeMasonryItems(container, masonry) {
  let state = masonryContainers.get(container)
  if (!state) {
    let pendingLayout = false
    const scheduleLayout = () => {
      if (pendingLayout) return
      pendingLayout = true
      requestAnimationFrame(() => {
        pendingLayout = false
        if (container.isConnected) masonry.layout()
      })
    }
    // Listen during capture: media load/error events do not bubble. This also
    // handles lazy images, responsive sources, fallbacks, and appended cards.
    for (const event of ["load", "error", "loadedmetadata"]) {
      container.addEventListener(event, scheduleLayout, true)
    }
    const sizes = new WeakMap()
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(entries => {
      for (const {target} of entries) {
        const {width, height} = target.getBoundingClientRect()
        const previous = sizes.get(target)
        sizes.set(target, {width, height})
        if (previous && (width !== previous.width || height !== previous.height)) scheduleLayout()
      }
    })
    state = {observer, sizes}
    masonryContainers.set(container, state)
    // Moving cards must keep pace with changing media heights, without a
    // transition that temporarily leaves them overlapping.
    masonry.option({transitionDuration: 0})
  }
  for (const item of masonry.getItemElements()) {
    if (state.sizes.has(item)) continue
    const {width, height} = item.getBoundingClientRect()
    state.sizes.set(item, {width, height})
    // Observe cards rather than the grid, whose height is changed by layout().
    state.observer?.observe(item)
  }
}

function getMasonryInstance(container) {
  if (typeof Masonry === "undefined" || !container.matches("[data-masonry-options]")) return null

  let masonry = Masonry.data(container)
  try {
    if (!masonry) {
      const options = JSON.parse(container.dataset.masonryOptions || "{}")
      masonry = new Masonry(container, {...options, transitionDuration: 0})
    }
    observeMasonryItems(container, masonry)
  } catch (err) {
    console.error("Unable to initialize Masonry:", err)
  }
  return masonry
}

function initializeMasonryContainers() {
  if (typeof Masonry === "undefined") return
  document.querySelectorAll("[data-masonry-options]").forEach(getMasonryInstance)
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initializeMasonryContainers, {once: true})
} else {
  initializeMasonryContainers()
}


$.fn.setButtonLoading = function (loadingText = "Loading...") {
  return this.each(function () {
    const $button = $(this)

    if ($button.data("loading-original-content") === undefined) {
      $button.data("loading-original-content", $button.contents().detach())
      const label = $button.attr("aria-label")
      if (label !== undefined) $button.data("loading-original-label", label)
    }

    const $spinner = $("<span>", {
      class: "spinner-border spinner-border-sm me-2",
      "aria-hidden": "true"
    })

    $button
      .prop("disabled", true)
      .addClass("disabled")
      .attr("aria-busy", "true")
      .attr("aria-disabled", "true")
      .empty()
      .append($spinner, document.createTextNode(String(loadingText)))
    if ($button.data("loading-original-label") !== undefined) $button.attr("aria-label", loadingText)
  })
}

$.fn.clearButtonLoading = function () {
  return this.each(function () {
    const $button = $(this)
    const originalContent = $button.data("loading-original-content")

    if (originalContent !== undefined) {
      $button.empty().append(originalContent).removeData("loading-original-content")
      const label = $button.data("loading-original-label")
      if (label !== undefined) $button.attr("aria-label", label).removeData("loading-original-label")
      $button.prop("disabled", false)
        .removeClass("disabled")
        .removeAttr("aria-busy aria-disabled")
    }
  })
}

function handleFormSubmit(formSelector, submitUrl, options = {}) {
  const {
    method = "POST",
    successMessage = "Success!",
    errorMessage = "Something went wrong. Please try again.",
    validationFailedMessage = "Please fix the highlighted fields.",
    rules = {},
    prepareData = data => data,
    onSuccess = () => {},
    onError = () => {},
    onFinally = () => {},
    beforeSubmit = async () => {},
    resetOnSuccess = true,
    loadingText = method === "PATCH" ? "Saving..." : "Submitting...",
    authRequired = true
  } = options

  const form = document.querySelector(formSelector)
  if (!form) return
  form.noValidate = true

  const submitBtn = form.querySelector("[type='submit']")
  const existingStatus = form.querySelector(".form-status")
  const statusDiv = existingStatus || document.createElement("div")
  statusDiv.className = "form-status alert d-none"
  statusDiv.setAttribute("role", "alert")
  if (!existingStatus) submitBtn.insertAdjacentElement("beforebegin", statusDiv)
  let submitting = false

  let validator = null
  const topicFields = new Set(Object.entries(rules)
    .filter(([, fieldRules]) => fieldRules.some(rule => rule.rule === "topics"))
    .map(([field]) => field))

  if (typeof window.JustValidate !== "undefined") {
    validator = new window.JustValidate(formSelector, {
      errorFieldCssClass: "is-invalid",
      errorLabelCssClass: "invalid-feedback",
      successFieldCssClass: "is-valid",
      successLabelCssClass: "valid-feedback",
      focusInvalidField: true,
      lockForm: true
    })

    Object.entries(rules).forEach(([field, fieldRules]) => {
      for (const fieldRuleId in fieldRules) {
        if (fieldRules[fieldRuleId].rule === "topics") {
          const {minCnt, maxCnt, minLen, maxLen} = fieldRules[fieldRuleId]
          fieldRules[fieldRuleId] = {
            validator: (value) => {
              if (!value) return true
              let values
              try {
                values = JSON.parse(value)
              } catch (error) {
                return false
              }
              if (!Array.isArray(values)) return true
              const normalizeKebab = form.elements[field].dataset.normalizeKebab === "true"
              const items = values
                .map(item => typeof item === "string" ? item : item.value)
                .map(item => normalizeKebab ? toKebabCase(item) : String(item || "").trim())
                .filter(Boolean)
              return items.length >= minCnt && items.length <= maxCnt && items.every(t => t.length >= minLen && t.length <= maxLen)
            }, errorMessage: `Values must be ${minCnt}–${maxCnt} items, ${minLen}–${maxLen} chars each`
          }
        }
      }

      validator.addField(`[name="${field}"]`, fieldRules)
    })

    validator.onSuccess(() => submitForm())
  } else {
    // The API remains authoritative when the validation library cannot load.
    $(form).on("submit", (e) => {
      e.preventDefault()
      return submitForm()
    })
  }

  async function submitForm() {
    if (submitting) return
    submitting = true
    $(submitBtn).setButtonLoading(loadingText)
    statusDiv.className = "form-status alert d-none"
    statusDiv.textContent = ""
    let msgClass = "danger"
    let msgIcon = "exclamation-triangle-fill"
    let msgText = errorMessage

    try {
      let data = {}
      form.querySelectorAll("input[name]:not([data-form-ignore]), select[name]:not([data-form-ignore]), textarea[name]:not([data-form-ignore])").forEach(input => {
        if (input.disabled) return

        // handle radio buttons separately
        if (input.type === "radio") {
          if (input.checked) data[input.name] = input.value
        } else if (input.type === "checkbox") {
          const sameNameCheckboxes = form.querySelectorAll(`input[type="checkbox"][name="${input.name}"]`)
          if (sameNameCheckboxes.length > 1) {
            if (!Array.isArray(data[input.name])) data[input.name] = []
            if (input.checked) data[input.name].push(input.value)
          } else {
            data[input.name] = input.checked
          }
        } else if (input.multiple) {
          data[input.name] = Array.from(input.selectedOptions).map(option => option.value)
        } else {
          const value = input.value.trim()
          data[input.name] = value === "" ? null : value
        }
        input.classList.remove("is-invalid") // reset invalid states
      })

      for (const field of topicFields) {
        let values = []
        try {
          values = JSON.parse(form.elements[field].value || "[]")
        } catch (error) {
          values = []
        }
        const normalizeKebab = form.elements[field].dataset.normalizeKebab === "true"
        data[field] = Array.isArray(values)
          ? values.map(item => typeof item === "string" ? item : item.value)
            .map(value => normalizeKebab ? toKebabCase(value) : String(value || "").trim())
            .filter(Boolean)
          : []
      }

      if (authRequired && !window.CONFIG.current_user) {
        msgText = "You need to be logged in to perform this action."
        msgClass = "warning"
        return
      }

      data = await prepareData(data)
      if (await beforeSubmit(data) === false) {
        msgText = ""
        return
      }

      const fileInputs = form.querySelectorAll("input[type=\"file\"]:not([data-form-ignore])")
      for (const input of fileInputs) {
        if (input.files.length === 0) continue
        const filename = await uploadPublicFile(input.files[0])
        delete data[input.name]
        data[input.name + "name"] = filename
      }

      const response = await ajaxResponse({
        url: typeof submitUrl === "function" ? submitUrl(data) : submitUrl,
        method,
        contentType: "application/json",
        data: JSON.stringify(data),
        dataType: "json"
      })
      let body = {}
      if (response.status !== 204) body = await response.json().catch(() => ({}))
      if (!response.ok) {
        const error = new Error(getApiErrorMessage(body, errorMessage))
        error.status = response.status
        error.details = body.details
        throw error
      }

      msgClass = "success"
      msgIcon = "check-circle-fill"
      if (resetOnSuccess) form.reset()
      if (validator) validator.refresh()
      msgText = await onSuccess(body) || successMessage
    } catch (error) {
      msgClass = "warning"
      msgText = error.message || errorMessage
      if ([409, 422].includes(error.status) && error.details && typeof error.details === "object") {
        msgText = validationFailedMessage
        const errors = {}
        Object.entries(error.details).forEach(([field, message]) => {
          const input = [...form.querySelectorAll("[name]")].find(input => input.name === field)
          if (!input) return
          const messageText = String(message).replace(/^Value error, /, "")
          if (validator) {
            const selector = `[name="${field}"]`
            if (!validator.fields[selector]) validator.addField(selector, [{validator: () => true, errorMessage: ""}])
            errors[selector] = messageText
          } else {
            input.classList.add("is-invalid")
            let feedback = input.nextElementSibling
            if (!feedback || !feedback.classList.contains("invalid-feedback")) {
              feedback = document.createElement("div")
              feedback.className = "invalid-feedback"
              input.insertAdjacentElement("afterend", feedback)
            }
            feedback.textContent = messageText
          }
        })
        if (validator) validator.showErrors(errors)
      } else if (error.status === 401) {
        msgText = "You need to be logged in to perform this action."
      }
      const customMessage = await onError(error)
      if (typeof customMessage === "string") msgText = customMessage
    } finally {
      $(submitBtn).clearButtonLoading()
      submitting = false
      statusDiv.className = `form-status alert${msgText ? " alert-" + msgClass : " d-none"}`
      if (msgClass === "success") {
        // Existing success callbacks may supply trusted application links.
        statusDiv.innerHTML = `<i class="bi bi-${msgIcon} me-2" aria-hidden="true"></i> ${msgText}`
      } else {
        const icon = document.createElement("i")
        icon.className = "bi bi-" + msgIcon + " me-2"
        icon.setAttribute("aria-hidden", "true")
        statusDiv.replaceChildren(icon, document.createTextNode(String(msgText)))
      }
      await onFinally()
    }
  }
  return validator
}

const imageUpload = document.getElementById("upload-image")
document.querySelectorAll("input[name='image_action']").forEach(radio => {
  radio.addEventListener("change", () => {
    if (imageUpload) imageUpload.style.display = radio.checked && radio.value === "replace" ? "block" : "none"
  })
})
const avatarUpload = document.getElementById("upload-avatar")
document.querySelectorAll("input[name='avatar_action']").forEach(radio => {
  radio.addEventListener("change", () => {
    if (avatarUpload) avatarUpload.style.display = radio.checked && radio.value === "replace" ? "block" : "none"
  })
})

// Load more
;(() => {
  $(document).on("click", ".btn-load-more", async function (event) {
    const btn = this
    event.preventDefault()
    if (btn.disabled) return

    const container = document.querySelector(btn.dataset.container)
    if (!container) return console.error("Container not found:", btn.dataset.container)

    const limit = btn.dataset.limit
    const url = btn.dataset.url
    const offset = btn.dataset.offset

    const $btn = $(btn)
    $btn.setButtonLoading()

    try {
      const u = new URL(url, window.location.origin)
      u.searchParams.set("offset", offset)
      u.searchParams.set("limit", limit)
      const resp = await ajaxResponse({url: u.toString(), method: "GET", dataType: "text"})
      if (!resp.ok) {
        console.log(`Request failed with status ${resp.status}`)
        btn.remove()
        return
      }

      const content = await resp.text()
      if (!container.isConnected) return
      if (content === "") {
        btn.remove()
        return
      }

      const fragment = document.createRange().createContextualFragment(content)
      const newElements = Array.from(fragment.children)
      if (container.id === "article-comments") {
        const focused = document.querySelector("[data-focused-comment]")
        if (focused && newElements.some(element => element.id === "comment-" + focused.dataset.focusedComment)) {
          focused.remove()
        }
      }
      const masonry = getMasonryInstance(container)
      container.append(fragment)

      if (masonry && newElements.length) {
        masonry.appended(newElements)
        observeMasonryItems(container, masonry)
      }

      const lastElement = container.lastElementChild
      const newOffset = lastElement.dataset.offset

      if (!newOffset || newOffset === offset) {
        btn.remove()
        return
      }

      btn.dataset.offset = newOffset
    } catch (err) {
      console.error(err)
    } finally {
      $btn.clearButtonLoading()
    }
  })

  // --- Auto-load support only for [data-auto-load] buttons ---
  const observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (entry.isIntersecting) {
        entry.target.click() // Trigger the same handler
      }
    }
  }, {
    rootMargin: "200px" // start loading earlier than fully visible
  })

// Attach observer only to buttons with data-auto-load
  $(".btn-load-more[data-auto-click]").each(function () {
    observer.observe(this)
  })
})();


// Topics input
(() => {
  const input = document.getElementById("topics-input")
  if (!input || typeof Tagify === "undefined") return
  const url = input.dataset.url
  const injectHidden = input.dataset.hasOwnProperty("injectHidden")
  const autoSubmit = input.dataset.hasOwnProperty("autoSubmit")
  const form = input.closest("form")
  const escapeHtml = value => String(value || "").replace(/[&<>"']/g, char => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    "\"": "&quot;",
    "'": "&#39;"
  })[char])

  const tagify = new Tagify(input, {
    whitelist: [], // maxTags: 3,
    tagTextProp: "name",
    enforceWhitelist: false, // validate: topic => /^[0-9A-Za-z-.#]{2,20}$/.test(topic.value) || "Invalid topic",
    transformTag(topicData) {
      // Keep an existing topic's slug/name pair intact. Only normalize free-form
      // values; replacing topics from the `add` event makes Tagify briefly see the
      // selected value twice and reject/remove it as a duplicate.
      if (!topicData.name || topicData.name === topicData.value) {
        topicData.value = toKebabCase(topicData.value)
        topicData.name = topicData.value
      }
    },
    templates: {
      dropdownItem(topicData) {
        const className = topicData.class ? ` ${topicData.class}` : ""
        const count = Number(topicData.articles_count)
        const badge = Number.isFinite(count) ? `<span class="badge text-bg-secondary flex-shrink-0">${escapeHtml(count.toLocaleString())} article${count === 1 ? "" : "s"}</span>` : ""
        return `<div ${this.getAttributes(topicData)} class="tagify__dropdown__item${className} d-flex justify-content-between align-items-center gap-3" tabindex="0" role="option"><span class="text-break">${escapeHtml(topicData.name || topicData.value)}</span>${badge}</div>`
      }
    },
    dropdown: {
      // enabled: 1,
      // maxItems: 10,
      closeOnSelect: true
    }
  })

  let controller // for aborting the previous fetch
  let currentSuggestions = []

  const toTopicItem = d => {
    if (typeof d === "string") return {value: d, name: d}
    const value = d.slug || d.value || d.name
    const name = d.name || d.slug || d.value
    return value ? {value, name, articles_count: d.articles_count} : null
  }

  if (injectHidden) {
    input.removeAttribute("name")
    // container for hidden inputs
    let hiddenContainer = document.createElement("div")
    hiddenContainer.style.display = "none"
    form.appendChild(hiddenContainer)

    // rebuild hidden inputs on change
    function syncHiddenInputs() {
      hiddenContainer.innerHTML = ""
      tagify.value.forEach(topic => {
        const hidden = document.createElement("input")
        hidden.type = "hidden"
        hidden.name = "topics"  // use "topics" so backend maps correctly
        hidden.value = topic.value
        hiddenContainer.appendChild(hidden)
      })
    }

    tagify.on("change", syncHiddenInputs)

    // Immediately sync hidden inputs for any preloaded topics
    if (tagify.value.length) {
      syncHiddenInputs()
    }
  }

  // event fired when user types
  tagify.on("input", onInput)

  function onInput(e) {
    const value = e.detail.value
    const prefix = toKebabCase(value)
    tagify.whitelist = []
    currentSuggestions = []
    tagify.dropdown.hide()

    controller && controller.abort()

    if (!prefix) {
      tagify.loading(false)
      return
    }

    controller = new AbortController()

    tagify.loading(true)

    const u = new URL(url, window.location.origin)
    u.searchParams.set("prefix", prefix)
    ajaxResponse({
      url: u.toString(),
      method: "GET",
      dataType: "json",
      signal: controller.signal
    })
      .then(async res => {
        if (!res.ok) {
          if ([409, 422].includes(res.status)) {
            const json = await res.json().catch(() => null)
            if (json?.details) {
              Object.entries(json.details).forEach(([field, msg]) => {
                input.classList.add("is-invalid")
                let feedback = input.nextElementSibling
                if (!feedback || !feedback.classList.contains("invalid-feedback")) {
                  feedback = document.createElement("div")
                  feedback.className = "invalid-feedback"
                  input.insertAdjacentElement("afterend", feedback)
                }
                feedback.textContent = msg
              })
            }
          } else {
            console.error(`Topics fetch failed with status ${res.status}`)
          }
          tagify.loading(false)
          return null
        }

        // success: clear any previous error state
        input.classList.remove("is-invalid")
        const feedback = input.nextElementSibling
        if (feedback && feedback.classList.contains("invalid-feedback")) {
          feedback.remove()
        }

        // parse JSON
        return await res.json()
      })
      .then(data => {
        if (!data) return
        currentSuggestions = data.map(toTopicItem).filter(Boolean)
        tagify.whitelist = currentSuggestions
        tagify.loading(false)
        tagify.dropdown.show(value)
      })
      .catch(err => {
        if (err.name !== "AbortError") console.error(err)
        tagify.loading(false)
      })
  }


  if (autoSubmit) {
    tagify.on("change", () => form.requestSubmit())
  }
})()

// Enable bootstrap tooltip
const tooltipTriggerList = document.querySelectorAll("[title], [data-bs-toggle=\"tooltip\"]")
const tooltipList = [...tooltipTriggerList].map(tooltipTriggerEl => new bootstrap.Tooltip(tooltipTriggerEl))

// Like/dislike article (article impression)
$(document).on("click", ".btn-article-like, .btn-article-dislike", function () {
  if (this.disabled) return
  const $btn = $(this)
  const articleId = $btn.data("article-id")
  const action = $btn.data("action")
  const url = formatUrl(window.CONFIG.update_article_impression_url, {article_id: articleId})

  const $otherButtons = $btn.closest(".article-impressions").find("button:enabled").not(this)
  $otherButtons.prop("disabled", true)
  $btn.setButtonLoading(action === "like" ? "Updating like..." : "Updating dislike...")

  $.ajax({
    url, method: "POST", timeout: 15000, contentType: "application/json", data: JSON.stringify({action}), success: function (res) {
      $btn.closest(".article-impressions").replaceWith(res)
    }, error: function (xhr) {
      console.error(`Error on article ${action}:`, xhr.responseText)
      alert(`Failed to ${action} article. Please try again.`)
    }, complete: function () {
      $btn.clearButtonLoading()
      $otherButtons.prop("disabled", false)
    }
  })
})

// Follow/block user (user impression)
$(document).on("click", ".btn-user-follow, .btn-user-block", function () {
  if (this.disabled) return
  const $btn = $(this)
  const userId = $btn.data("user-id")
  const action = $btn.data("action")
  const url = formatUrl(window.CONFIG.update_user_impression_url, {user_id: userId})

  const active = $btn.hasClass("active")
  const $otherButtons = $btn.closest(".user-impressions").find("button:enabled").not(this)
  $otherButtons.prop("disabled", true)
  $btn.setButtonLoading(action === "follow" ? (active ? "Unfollowing..." : "Following...") :
    (active ? "Unblocking..." : "Blocking..."))

  $.ajax({
    url, method: "POST", timeout: 15000, contentType: "application/json", data: JSON.stringify({action}), success: function (res) {
      $btn.closest(".user-impressions").replaceWith(res)
    }, error: function (xhr) {
      console.error(`Error on user ${action}:`, xhr.responseText)
      alert(`Failed to ${action} user. Please try again.`)
    }, complete: function () {
      $btn.clearButtonLoading()
      $otherButtons.prop("disabled", false)
    }
  })
})

const getApiErrorMessage = (errorBody, fallbackMessage) => {
  const details = errorBody?.details
  if (typeof details === "string" && details) return details
  if (details && typeof details === "object") {
    const messages = Object.values(details).filter(Boolean)
    if (messages.length > 0) return messages.join(" ")
  }
  return errorBody?.message || fallbackMessage
}

const uploadPublicFile = async function (file, progress = undefined, endpoint = window.CONFIG.upload_public_file_url) {
  try {
    const formData = new FormData()
    formData.append("file", file)

    // Upload to your existing endpoint
    const uploadResponse = await ajaxResponse({
      url: endpoint,
      method: "POST",
      data: formData,
      processData: false,
      contentType: false,
      dataType: "json"
    })

    if (!uploadResponse.ok) {
      let errorBody = {}
      try {
        errorBody = await uploadResponse.json()
      } catch (_) {
      }
      throw new Error(getApiErrorMessage(errorBody, "File upload failed (" + uploadResponse.status + ")"))
    }

    return await uploadResponse.json()
  } catch (err) {
    console.error("Image upload failed:", err)
    throw err
  }
}

if (window.CONFIG.init_tinymce) {
  $("textarea.editor").tinymce({
    skin: "bootstrap",
    plugins: "importcss autolink code fullscreen image link codesample table charmap advlist lists autosave",
    menubar: false,
    toolbar: "h2 h3 blockquote bold italic underline strikethrough align numlist bullist outdent indent "
      + "link image table charmap codesample removeformat code fullscreen",
    autosave_ask_before_unload: true,
    contextmenu: false,
    content_css: ["default", ...window.CONFIG.css_filenames],
    width: "100%",
    height: 1000,
    content_style: "body { min-height: 100%; margin: .75rem!important }",
    browser_spellcheck: true,
    powerpaste_allow_local_images: true,
    powerpaste_word_import: "clean",
    powerpaste_html_import: "clean",
    valid_elements: "img[src|alt],"
      + "h2[id],h3[id],h4[id],h5[id],h6[id],"
      + "a[href|target|title],"
      + "b/strong,i/em,u,span[class],"
      + "ul,ol,li,"
      + "table[class|border|cellpadding|cellspacing],thead,tbody,tfoot,tr,th[colspan|rowspan],td[colspan|rowspan],"
      + "div[class],br,p,pre[class],code[class],blockquote",
    relative_urls: false,
    convert_urls: false,
    table_default_attributes: {class: "table"},
    table_class_list: [
      {title: "Regular", value: "table"},
      {title: "Striped", value: "table table-striped"},
      {title: "Bordered", value: "table table-bordered"}
    ],
    link_default_target: "_blank",
    link_target_list: false,
    link_context_toolbar: true,
    images_reuse_filename: true,
    image_title: false,
    image_dimensions: false,
    images_upload_handler: async (blobInfo, progress) => {
      const filename = await uploadPublicFile(blobInfo.blob(), progress, window.CONFIG.upload_article_image_url)
      return formatUrl(window.CONFIG.static_relative_url, {filename})
    },
    codesample_languages: [
      {text: "HTML/XML", value: "markup"},
      {text: "JavaScript", value: "javascript"},
      {text: "TypeScript", value: "typescript"},
      {text: "Python", value: "python"},
      {text: "CSS", value: "css"},
      {text: "SCSS", value: "scss"},
      {text: "PHP", value: "php"},
      {text: "Ruby", value: "ruby"},
      {text: "Go", value: "go"},
      {text: "C", value: "c"},
      {text: "C++", value: "cpp"},
      {text: "C#", value: "csharp"},
      {text: "Java", value: "java"},
      {text: "Bash/Shell", value: "bash"},
      {text: "JSON", value: "json"},
      {text: "YAML", value: "yaml"},
      {text: "SQL", value: "sql"}
    ],
    setup: (editor) => {
      editor.on("init", () => {
        editor.getContainer().style.transition = "border-color 0.15s ease-in-out, box-shadow 0.15s ease-in-out"
      })
      editor.on("focus", () => {
        editor.getContainer().style.boxShadow = "0 0 0 .2rem rgba(0, 123, 255, .25)"
        editor.getContainer().style.borderColor = "#80bdff"
      })
      editor.on("blur", () => {
        editor.getContainer().style.boxShadow = ""
        editor.getContainer().style.borderColor = ""
      })
      editor.on("NodeChange", (e) => {
        if (e && e.element.nodeName === "TABLE" && !e.element.className) {
          e.element.className = "table"
        }
        if (e && e.element.nodeName === "IMG" && !e.element.alt) {
          e.element.alt = prompt("Enter a short description (alt text) for the image:", "") || "Image"
        }
        if (e && e.element.nodeName === "A") {
          e.element.target = "_blank"
          e.element.rel = "noopener noreferrer"
        }
      })
      editor.on("GetContent", function (e) {
        e.content = e.content
          .replace(/<p>\s*<\/p>/g, "<br>")
          .replace(/^(<br\s*\/?>\s*)+/i, "")
          .replace(/(<br\s*\/?>\s*)+$/i, "")
          .trim()
      })
      editor.on("change keyup", () => {
        tinymce.triggerSave()
      })
    }
  })
}

if (typeof Prism !== "undefined") {
  Prism.plugins.autoloader.languages_path = "https://cdn.jsdelivr.net/npm/prismjs@1.x/components/"
  Prism.highlightAll()
}

$(function () {
  const $cookieAlert = $("#cookie-alert")
  const $acceptBtn = $("#accept-cookies")

  if (localStorage.getItem("cookiesAccepted")) {
    $cookieAlert.remove()
    return
  }

  $cookieAlert.addClass("show")

  $acceptBtn.on("click", function () {
    localStorage.setItem("cookiesAccepted", "true")
    $cookieAlert.fadeOut(300, function () {
      $(this).remove()
    })
  })
})

$(function () {
  $(".copy-url button").on("click", function () {
    const $btn = $(this)
    const $input = $btn.closest(".input-group").find("input")
    const textToCopy = $input.val()

    navigator.clipboard.writeText(textToCopy).then(() => {
      // Temporary icon swap for visual feedback
      $btn.find("i").removeClass("bi-copy").addClass("bi-check")

      // Create tooltip programmatically
      const tooltip = new bootstrap.Tooltip($btn[0], {
        title: "Copied!",
        placement: "top",
        trigger: "manual"
      })

      // Show tooltip and clean up after 1s
      tooltip.show()
      setTimeout(() => {
        tooltip.hide()
        tooltip.dispose()
        $btn.find("i").removeClass("bi-check").addClass("bi-copy")
      }, 1000)

    }).catch(() => {
      // Fallback for older browsers
      $input[0].select()
      document.execCommand("copy")
    })
  })
})

$(function () {
  const canonicalUrl = document.querySelector('link[rel="canonical"]')?.href || window.location.href
  const pageUrl = encodeURIComponent(canonicalUrl)
  const pageTitle = encodeURIComponent(document.title)

  const shareText = encodeURIComponent(`${document.title}\n${canonicalUrl}`)

  $(".share-btn.whatsapp").attr("href", `https://wa.me/?text=${shareText}`)
  $(".share-btn.telegram").attr("href", `https://t.me/share/url?url=${pageUrl}&text=${pageTitle}`)
  $(".share-btn.twitter").attr("href", `https://x.com/intent/tweet?url=${pageUrl}&text=${pageTitle}`)
  $(".share-btn.bluesky").attr("href", `https://bsky.app/intent/compose?text=${shareText}`)
  $(".share-btn.threads").attr("href", `https://www.threads.com/intent/post?text=${shareText}`)
  $(".share-btn.facebook").attr("href", `https://www.facebook.com/sharer/sharer.php?u=${pageUrl}`)
  $(".share-btn.linkedin").attr("href", `https://www.linkedin.com/sharing/share-offsite/?url=${pageUrl}`)
  $(".share-btn.reddit").attr("href", `https://www.reddit.com/submit?url=${pageUrl}&title=${pageTitle}`)
  $(".share-btn.email").attr("href", `mailto:?subject=${pageTitle}&body=${shareText}`)
})

// Topic subscriptions
$(document).on("click", ".btn-topic-subscription", function () {
  if (this.disabled) return
  const button = $(this)
  const block = button.closest(".topic-subscription-block, .topic-subscription-item")
  const message = block.find(".topic-subscription-message")
  const subscriptionId = button.attr("data-topic-subscription-id")
  button.setButtonLoading(subscriptionId ? "Unsubscribing..." : "Subscribing...")
  const request = subscriptionId
    ? $.ajax({
      url: formatUrl(window.CONFIG.delete_topic_subscription_url, {topic_subscription_id: subscriptionId}),
      method: "DELETE",
      timeout: 15000
    })
    : $.ajax({
      url: window.CONFIG.create_topic_subscription_url,
      method: "POST",
      timeout: 15000,
      contentType: "application/json",
      data: JSON.stringify({topics: JSON.parse(button.attr("data-topics"))})
    })
  request.done((html) => {
    if (block.hasClass("topic-subscription-item")) {
      block.remove()
      const interestsContent = $("#profile-interests-content")
      if (interestsContent.length && !interestsContent.find(".topic-subscription-item").length) {
        interestsContent.html('<div class="text-muted small topic-subscription-empty">You have no interests.</div>')
      }
    } else {
      block.replaceWith(html)
    }
  })
    .fail((xhr) => {
      message.text(xhr.responseJSON?.detail?.message || "Unable to update topic subscription.");
    })
    .always(() => button.clearButtonLoading())
})


$(document).on("click", ".share[data-share-url] .share-btn", function () {
  const platform = this.dataset.sharePlatform
  if (!platform) return
  fetch(this.closest(".share").dataset.shareUrl, {
    method: "POST", credentials: "include", keepalive: true,
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({channel: `${platform}_share_click`, event_id: crypto.randomUUID()})
  }).catch(() => {})
})

$(document).on("click", ".btn-comment-reaction", async function () {
  const button = this
  if (button.disabled) return
  const block = button.closest(".comment-impressions")
  const buttons = block.querySelectorAll("button:enabled")
  const $button = $(button).setButtonLoading("Updating reaction...")
  buttons.forEach(value => { value.disabled = true })
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), 15000)
  try {
    const response = await fetch(button.dataset.url, {
      method: "POST", credentials: "include", signal: controller.signal, headers: {"Content-Type": "application/json"},
      body: JSON.stringify({action: button.dataset.action})
    })
    if (!response.ok) throw new Error("Could not update this reaction. Refresh the page and try again.")
    const data = await response.json()
    $button.clearButtonLoading()
    block.querySelector(".comment-likes-count").textContent = data.likes_count
    block.querySelector(".comment-dislikes-count").textContent = data.dislikes_count
  } catch (error) {
    alert(error.message)
  } finally {
    clearTimeout(timeout)
    $button.clearButtonLoading()
    buttons.forEach(value => { value.disabled = false })
  }
})


function initializeSiteNotifications(root) {
  const pollInterval = 30000
  let presenceInterval = 300000
  const statusKey = "sysdespro-notifications-status:" + root.dataset.userId
  const presenceKey = "sysdespro-presence:" + root.dataset.userId
  const seenKey = "sysdespro-notifications-seen:" + root.dataset.userId
  const load = key => {try {return JSON.parse(localStorage.getItem(key))} catch (_) {return null}}
  const save = (key, value) => {try {localStorage.setItem(key, JSON.stringify(value))} catch (_) {}}
  const previous = load(statusKey)
  const initialRevision = Number(root.dataset.revision) || 0
  let unread = Number(root.dataset.unread) || 0
  let revision = initialRevision
  let lastSeen = Number(root.dataset.lastSeen) || 0
  let lastPresenceAt = Math.max(lastSeen, Number(load(presenceKey)) || 0)
  let lastStatusAt = Date.now()
  let activityAt = Date.now()
  let menuOpen = false
  let loading = false
  let toastWanted = false
  let polling = false
  let beating = false
  let closed = false
  const seenValues = load(seenKey)
  const seen = new Set(Array.isArray(seenValues) ? seenValues : [])
  const items = root.querySelector("#site-notification-items")
  const toggle = root.querySelector("#site-notifications-toggle")
  const request = async (url, data, keepalive = false) => {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), 20000)
    try {
      const options = {credentials: "include", cache: "no-store", signal: controller.signal,
        headers: {Accept: "application/json"}, keepalive}
      if (data) {
        options.method = "POST"
        options.headers["Content-Type"] = "application/json"
        options.body = JSON.stringify(data)
      }
      const response = await fetch(url, options)
      if (!response.ok) {
        if (response.status === 403 && (await response.json().catch(() => null))?.details?.account_status === "banned") {
          closed = true
          window.location.reload()
        }
        throw new Error("Please try again.")
      }
      const result = await response.json()
      if (result.user_id !== root.dataset.userId) {
        closed = true
        window.location.reload()
        throw new Error("The account changed. Reload this page.")
      }
      return result
    } finally {clearTimeout(timer)}
  }
  const icon = name => {
    const element = document.createElement("i")
    element.className = "bi bi-" + name
    element.setAttribute("aria-hidden", "true")
    return element
  }
  const toast = notification => {
    let container = document.getElementById("site-notification-toasts")
    if (!container) {
      container = document.createElement("div")
      container.id = "site-notification-toasts"
      container.className = "toast-container position-fixed bottom-0 end-0 p-3"
      container.setAttribute("aria-live", "polite")
      document.body.append(container)
    }
    const card = document.createElement("div")
    card.className = "toast show mb-2"
    card.setAttribute("role", "status")
    const header = document.createElement("div")
    header.className = "toast-header gap-2"
    const title = document.createElement("strong")
    title.className = "me-auto text-break"
    title.textContent = notification.title
    const dismiss = document.createElement("button")
    dismiss.type = "button"
    dismiss.className = "btn btn-sm btn-dark p-0"
    dismiss.setAttribute("aria-label", "Dismiss notification")
    dismiss.append(icon("x-lg"))
    dismiss.addEventListener("click", () => card.remove())
    header.append(icon(notification.icon || "bell"), title, dismiss)
    const body = document.createElement("div")
    body.className = "toast-body text-break"
    const text = document.createElement("p")
    text.className = "mb-2"
    text.textContent = notification.message
    body.append(text)
    if (notification.url) {
      const link = document.createElement("a")
      link.href = notification.url
      link.className = "btn btn-dark btn-sm"
      link.dataset.notificationLink = notification.id
      link.append(icon("arrow-right"), document.createTextNode(" Open"))
      body.append(link)
    }
    card.append(header, body)
    container.append(card)
    setTimeout(() => card.remove(), 10000)
  }
  const render = notifications => {
    const rows = notifications.map(notification => {
      const row = document.createElement("div")
      row.className = "d-flex align-items-start gap-2 border-bottom p-2"
      row.dataset.notificationItem = notification.id
      const link = document.createElement("a")
      link.href = notification.url
      link.className = "flex-grow-1 text-decoration-none link-body-emphasis text-break"
      link.dataset.notificationLink = notification.id
      const title = document.createElement("strong")
      title.textContent = notification.title
      const text = document.createElement("p")
      text.className = "small mb-0"
      text.textContent = notification.message
      link.append(title, text)
      row.append(icon(notification.icon), link)
      if (!notification.is_read) {
        row.dataset.notificationUnread = "true"
        const read = document.createElement("button")
        read.type = "button"
        read.className = "btn btn-dark btn-sm"
        read.dataset.readNotification = notification.id
        read.setAttribute("aria-label", "Mark notification as read")
        read.append(icon("check2"))
        row.append(read)
      }
      return row
    })
    if (rows.length) items.replaceChildren(...rows)
    else {
      const empty = document.createElement("p")
      empty.className = "small text-body-secondary px-2 mb-0"
      empty.textContent = "You're all caught up."
      items.replaceChildren(empty)
    }
  }
  const loadNotifications = async (showToasts = false) => {
    toastWanted ||= showToasts
    if (loading || closed) return
    loading = true
    items.setAttribute("aria-busy", "true")
    if (menuOpen) {
      const spinner = document.createElement("span")
      spinner.className = "spinner-border spinner-border-sm me-2"
      spinner.setAttribute("aria-hidden", "true")
      items.replaceChildren(spinner, document.createTextNode("Loading notifications…"))
    }
    try {
      const url = new URL(root.dataset.historyUrl)
      url.searchParams.set("limit", "10")
      const data = await request(url)
      if (closed) return
      render(data.notifications)
      const fresh = data.notifications.filter(item => !item.is_read && item.delivery === "web" && !seen.has(item.id))
      if (toastWanted && !document.hidden && (!document.hasFocus || document.hasFocus())) fresh.slice(0, 3).forEach(toast)
      data.notifications.forEach(item => seen.add(item.id))
      save(seenKey, [...seen].slice(-100))
    } catch (_) {
      if (menuOpen) items.textContent = "Could not load notifications. Close and reopen to retry."
    } finally {
      items.setAttribute("aria-busy", "false")
      loading = false
      toastWanted = false
    }
  }
  const paint = () => {
    root.querySelectorAll("[data-unread-notifications]").forEach(badge => {
      badge.textContent = unread > 99 ? "99+" : String(unread)
      badge.hidden = unread === 0
    })
    toggle.setAttribute("aria-label", "Notifications, " + unread + " unread")
  }
  const apply = (state, announce = false, persist = true) => {
    if (Number(state.revision) < revision) return
    const changed = Number(state.revision) > revision
    unread = Math.max(0, Number(state.unread_count) || 0)
    revision = Number(state.revision) || 0
    lastSeen = Math.max(lastSeen, Number(state.last_seen_at) || 0)
    presenceInterval = Number(state.presence_interval_ms) || presenceInterval
    lastStatusAt = persist ? Date.now() : Number(state.at) || Date.now()
    if (persist) save(statusKey, {unread_count: unread, revision, last_seen_at: lastSeen, at: lastStatusAt})
    paint()
    if (changed && !document.hidden && (menuOpen || announce && unread > 0)) loadNotifications(announce)
  }
  const heartbeat = async () => {
    const now = Date.now()
    const last = Math.max(lastSeen, lastPresenceAt)
    if (beating || closed || document.hidden || now - activityAt > 60000 || now - last < presenceInterval) return false
    beating = true
    lastStatusAt = now
    try {
      const state = await request(root.dataset.presenceUrl, {})
      lastPresenceAt = Date.now()
      save(presenceKey, lastPresenceAt)
      apply(state, true)
    } catch (_) {} finally {beating = false}
    return true
  }
  const tick = async () => {
    if (closed || document.hidden) return
    if (await heartbeat()) return
    const cached = load(statusKey)
    if (cached && cached.revision > revision) apply(cached, false, false)
    const last = Math.max(lastStatusAt, Number(cached?.at) || 0)
    if (polling || Date.now() - last < pollInterval) return
    polling = true
    try {apply(await request(root.dataset.statusUrl), true)} catch (_) {} finally {polling = false}
  }
  const activity = () => {activityAt = Date.now(); heartbeat()}
  const visibility = () => {if (!document.hidden) {activityAt = Date.now(); tick(); if (menuOpen) loadNotifications()}}
  const storage = event => {
    if (event.key === presenceKey) {
      try {lastPresenceAt = Math.max(lastPresenceAt, Number(JSON.parse(event.newValue)) || 0)} catch (_) {}
      return
    }
    if (event.key !== statusKey || !event.newValue) return
    try {apply(JSON.parse(event.newValue), false, false)} catch (_) {}
  }
  const pendingReads = new Set()
  const read = async (identifier, button) => {
    if (closed || pendingReads.has(identifier) || button?.disabled) return
    pendingReads.add(identifier)
    if (button) {
      button.disabled = true
      button.setAttribute("aria-busy", "true")
    }
    try {
      const state = await request(root.dataset.readUrl.replace("notification-id", identifier), {}, true)
      apply(state)
      document.querySelectorAll('[data-notification-item="' + identifier + '"]').forEach(row => {
        delete row.dataset.notificationUnread
        row.querySelectorAll("[data-read-notification], [data-notification-unread-badge]").forEach(item => item.remove())
      })
    } catch (_) {
      if (!closed) toast({title: "Could not update notification", message: "Please try again.", icon: "exclamation-circle"})
    } finally {
      pendingReads.delete(identifier)
      if (button) {
        button.disabled = false
        button.removeAttribute("aria-busy")
      }
    }
  }
  const click = event => {
    const button = event.target.closest("[data-read-notification]")
    const link = event.target.closest("[data-notification-link]")
    if (button) read(button.dataset.readNotification, button)
    else if (link) read(link.dataset.notificationLink)
  }
  const openNotifications = () => {menuOpen = true; loadNotifications()}
  toggle.addEventListener("click", () => {
    if (toggle.getAttribute("aria-expanded") !== "true") openNotifications()
  })
  toggle.addEventListener("show.bs.dropdown", openNotifications)
  toggle.addEventListener("hidden.bs.dropdown", () => {menuOpen = false})
  document.addEventListener("click", click)
  document.addEventListener("visibilitychange", visibility)
  ;["pointerdown", "keydown", "scroll", "touchstart"].forEach(name => document.addEventListener(name, activity, {passive: true}))
  window.addEventListener("storage", storage)
  const changedOnNavigation = previous && initialRevision > previous.revision && unread > 0
  if (previous && previous.revision > revision) apply(previous, false, false)
  else apply({unread_count: unread, revision, last_seen_at: lastSeen})
  if (changedOnNavigation) loadNotifications(true)
  const timer = setInterval(tick, 15000)
  window.addEventListener("pagehide", () => {
    closed = true
    clearInterval(timer)
    document.removeEventListener("click", click)
    document.removeEventListener("visibilitychange", visibility)
    ;["pointerdown", "keydown", "scroll", "touchstart"].forEach(name => document.removeEventListener(name, activity))
    window.removeEventListener("storage", storage)
  }, {once: true})
  window.addEventListener("pageshow", event => {if (event.persisted) window.location.reload()})
  heartbeat()
}

document.addEventListener("DOMContentLoaded", () => {
  const root = document.getElementById("site-notifications")
  if (root && window.CONFIG?.current_user?.status !== "banned") initializeSiteNotifications(root)
})

// Detail and private-list bookmark states are rendered by the server.
function initializeBookmarks() {
  if (!window.CONFIG?.current_user || !window.CONFIG.update_bookmark_url) return
  const busy = new Set()
  const controls = id => [...document.querySelectorAll(".btn-article-bookmark")]
    .filter(button => button.dataset.articleId === id && !button.dataset.bookmarkDisabled)
  const paint = (id, saved, count) => {
    for (const button of controls(id)) {
      button.dataset.bookmarkSaved = String(saved)
      button.disabled = false
      button.removeAttribute("aria-busy")
      button.setAttribute("aria-pressed", String(saved))
      button.setAttribute("aria-label", saved ? "Remove bookmark" : "Bookmark this article")
      button.title = saved ? "Remove bookmark" : "Bookmark this article"
      button.classList.toggle("btn-success", saved)
      button.classList.toggle("btn-light", !saved)
      button.querySelector("i").className = `bi bi-bookmark${saved ? "-fill" : ""}`
      button.querySelector("span").textContent = saved ? "Bookmarked" : "Bookmark"
    }
    for (const counter of document.querySelectorAll("[data-bookmarks-count]")) {
      if (counter.dataset.bookmarksCount !== id) continue
      counter.dataset.count = String(count)
      counter.textContent = count.toLocaleString("en-US")
      counter.classList.toggle("d-none", count === 0)
      const stat = counter.closest("[data-bookmarks-stat]")
      if (stat) {
        stat.classList.toggle("d-none", count === 0)
        stat.classList.toggle("d-inline-flex", count > 0)
      }
    }
  }
  const request = async (url, body) => {
    const controller = new AbortController()
    const timeout = setTimeout(() => controller.abort(), 10000)
    try {
      const response = await fetch(url, {method: "POST", credentials: "include", signal: controller.signal,
        headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)})
      if (!response.ok) throw new Error("Bookmark request failed")
      return await response.json()
    } finally {
      clearTimeout(timeout)
    }
  }
  document.addEventListener("click", async event => {
    const button = event.target.closest(".btn-article-bookmark")
    if (!button || button.disabled || button.dataset.bookmarkDisabled) return
    event.preventDefault()
    const id = button.dataset.articleId
    if (busy.has(id)) return
    const saved = button.dataset.bookmarkSaved !== "true"
    busy.add(id)
    const pendingControls = controls(id)
    for (const control of pendingControls) $(control).setButtonLoading(saved ? "Bookmarking..." : "Removing bookmark...")
    const restoreControls = () => {
      for (const control of pendingControls) $(control).clearButtonLoading()
    }
    try {
      const result = await request(window.CONFIG.update_bookmark_url.replace("{article_id}", encodeURIComponent(id)),
        {saved})
      if (typeof result.saved !== "boolean" || !Number.isSafeInteger(result.bookmarks_count)
          || result.bookmarks_count < 0) throw new Error("Invalid bookmark state")
      // Restore the detached icon, label and counter before updating their state.
      restoreControls()
      paint(id, result.saved, result.bookmarks_count)
      if (result.saved) {
        document.dispatchEvent(new CustomEvent("article-bookmarked", {detail: {articleId: id}}))
      }
      if (!result.saved) {
        const grid = document.getElementById("bookmarked-articles")
        if (grid) {
          for (const control of controls(id)) if (grid.contains(control)) control.closest(".article")?.remove()
          if (!grid.querySelector(".article")) document.getElementById("bookmarks-empty")?.classList.remove("d-none")
        }
      }
    } catch (_) {
      restoreControls()
      window.alert("Could not update bookmark. Please try again")
    } finally {
      busy.delete(id)
    }
  })
}

function initializeGuestEngagement() {
  if (window.CONFIG.current_user || !window.CONFIG.guest_engagement_enabled || !window.bootstrap?.Modal) return
  const popup = document.getElementById("guest-signup-article")
  if (!popup) return
  const sessionKey = "guest-engagement-v1"
  const dismissalKey = "guest-signup-dismissed-at"
  const cooldown = 7 * 24 * 60 * 60 * 1000
  let state
  function coolingDown() {
    const dismissed = Number(localStorage.getItem(dismissalKey) || 0)
    return dismissed > 0 && Date.now() - dismissed < cooldown
  }
  try {
    if (coolingDown()) return
    localStorage.setItem(dismissalKey, localStorage.getItem(dismissalKey) || "0")
    const saved = JSON.parse(sessionStorage.getItem(sessionKey) || "null")
    state = saved && Array.isArray(saved.views) && Array.isArray(saved.copies)
      ? saved : {views: [], copies: [], activeMs: 0, shown: false}
    if (state.shown) return
    state.activeMs = Math.max(0, Math.min(60000, Number(state.activeMs) || 0))
    sessionStorage.setItem(sessionKey, JSON.stringify(state))
  } catch (_) {
    return // Without working storage, frequency limits cannot be respected.
  }
  let enabled = true
  let lastTick = Date.now()
  let lastInteraction = Date.now()
  let timer
  const articleId = document.querySelector("article[data-article-id]")?.dataset.articleId
  function save() {
    try { sessionStorage.setItem(sessionKey, JSON.stringify(state)) }
    catch (_) { enabled = false; clearInterval(timer) }
  }
  function foreground() {
    return document.visibilityState === "visible" && document.hasFocus()
  }
  function tick() {
    const now = Date.now()
    const elapsed = Math.max(0, Math.min(5000, now - lastTick))
    lastTick = now
    if (!enabled || state.shown) return
    try { if (coolingDown()) { enabled = false; clearInterval(timer); return } }
    catch (_) { enabled = false; clearInterval(timer); return }
    if (!foreground()) return
    if (articleId && !state.views.includes(articleId) && state.views.length < 3) state.views.push(articleId)
    state.activeMs = Math.min(60000, state.activeMs + elapsed)
    save()
    const eligible = state.views.length >= 3 && state.activeMs >= 60000
    if (!enabled || !eligible || now - lastInteraction < 3000) return
    if (document.querySelector(".modal.show, .modal.showing, .offcanvas.show") ||
        document.activeElement?.closest("input, textarea, select, [contenteditable]:not([contenteditable=false])")) return
    state.shown = true
    save()
    if (!enabled) return
    clearInterval(timer)
    popup.addEventListener("hidden.bs.modal", () => {
      try { localStorage.setItem(dismissalKey, String(Date.now())) } catch (_) { /* Session limit still applies */ }
    }, {once: true})
    window.bootstrap.Modal.getOrCreateInstance(popup).show()
  }
  for (const name of ["pointerdown", "keydown", "scroll"]) {
    document.addEventListener(name, () => { lastInteraction = Date.now() }, {passive: true})
  }
  document.addEventListener("visibilitychange", () => { lastTick = Date.now() })
  window.addEventListener("pagehide", () => { clearInterval(timer); save() })
  window.addEventListener("pageshow", event => {
    if (!event.persisted || !enabled) return
    try {
      const latest = JSON.parse(sessionStorage.getItem(sessionKey) || "null")
      if (latest && Array.isArray(latest.views) && Array.isArray(latest.copies)) state = latest
    } catch (_) { enabled = false; return }
    if (!state.shown) {
      lastTick = lastInteraction = Date.now()
      timer = setInterval(tick, 1000)
    }
  })
  timer = setInterval(tick, 1000)
  tick()
}


async function authActionRequest(url, body, {keepalive = false} = {}) {
  const response = await fetch(url, {
    method: "POST", credentials: "include", headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body), signal: AbortSignal.timeout(15000), keepalive
  })
  if (!response.ok) {
    let detail
    try { detail = (await response.json()).detail } catch (_) { /* Use the fallback message */ }
    throw new Error(typeof detail === "string" ? detail : "Could not finish this action. Please try again")
  }
  return response.json()
}

function showRegistrationWelcome(destination) {
  const welcome = document.getElementById("registration-welcome")
  if (!welcome || !window.bootstrap?.Modal) return false
  welcome.addEventListener("shown.bs.modal", () => {
    authActionRequest(window.CONFIG.welcome_seen_url, {}, {keepalive: true}).catch(() => {
      // Keep the account pending so a later visit can retry delivery.
    })
  }, {once: true})
  if (destination) {
    welcome.addEventListener("hidden.bs.modal", () => window.location.replace(destination), {once: true})
  }
  window.bootstrap.Modal.getOrCreateInstance(welcome).show()
  return true
}

function initializeAuthActions() {
  document.addEventListener("click", async event => {
    const link = event.target.closest("a[data-auth-action]")
    if (!link || window.CONFIG.current_user || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
    event.preventDefault()
    if (link.dataset.authBusy) return
    link.dataset.authBusy = "true"
    $(link).setButtonLoading("Opening sign-in...")
    const error = link.parentElement.querySelector("[data-auth-error]")
    error?.remove()
    try {
      const body = {action: link.dataset.authAction, target: link.dataset.authTarget,
        return_url: new URL(link.href, window.location.href).searchParams.get("redirect_url") || window.location.pathname + window.location.search + window.location.hash}
      if (link.dataset.authTopics) body.topics = JSON.parse(link.dataset.authTopics)
      const result = await authActionRequest(window.CONFIG.begin_auth_action_url, body)
      window.location.assign(result.login_url)
    } catch (error) {
      const message = document.createElement("span")
      message.dataset.authError = "true"
      message.className = "d-block small text-danger"
      message.setAttribute("role", "alert")
      message.textContent = error.message
      link.after(message)
    } finally {
      delete link.dataset.authBusy
      $(link).clearButtonLoading()
    }
  })

  const completion = document.getElementById("auth-completion")
  if (!completion) {
    if (window.CONFIG.current_user?.status !== "banned" && window.CONFIG.welcome_pending) showRegistrationWelcome()
    return
  }
  const message = document.getElementById("auth-action-message")
  const retry = document.getElementById("auth-action-retry")
  const skip = document.getElementById("auth-action-skip")
  let busy = false
  async function complete(skipAction = false) {
    if (busy) return
    busy = true
    retry.disabled = skip.disabled = true
    message.textContent = "Finishing your action…"
    try {
      const result = await authActionRequest(window.CONFIG.complete_auth_action_url, {skip: skipAction})
      const destination = result.redirect_url
      if (result.welcome && showRegistrationWelcome(destination)) {
        message.textContent = "You’re all set"
        retry.classList.add("d-none")
        skip.classList.add("d-none")
      } else {
        window.location.replace(destination)
      }
    } catch (error) {
      message.textContent = error.message
      retry.classList.remove("d-none")
      skip.classList.remove("d-none")
      retry.disabled = skip.disabled = false
      busy = false
    }
  }
  retry.addEventListener("click", () => complete())
  skip.addEventListener("click", () => complete(true))
  complete()
}

document.addEventListener("DOMContentLoaded", () => {
  initializeBookmarks()
  initializeAuthActions()
})


document.addEventListener("DOMContentLoaded", initializeGuestEngagement)

function initializeLocalDates() {
  const selector = "time[data-local-date]"
  const options = {month: "short", day: "2-digit"}
  const shortDate = new Intl.DateTimeFormat(undefined, options)
  const longDate = new Intl.DateTimeFormat(undefined, {...options, year: "numeric"})
  const localize = element => {
    const date = new Date(element.dateTime)
    if (Number.isNaN(date.getTime())) return
    const formatter = date.getFullYear() === new Date().getFullYear() ? shortDate : longDate
    element.textContent = formatter.format(date)
  }
  document.querySelectorAll(selector).forEach(localize)
  new MutationObserver(changes => {
    for (const change of changes) {
      for (const node of change.addedNodes) {
        if (node.nodeType !== Node.ELEMENT_NODE) continue
        if (node.matches(selector)) localize(node)
        node.querySelectorAll(selector).forEach(localize)
      }
    }
  }).observe(document.body, {childList: true, subtree: true})
}

document.addEventListener("DOMContentLoaded", initializeLocalDates)

document.addEventListener("DOMContentLoaded", () => {
  const expiries = Array.from(document.querySelectorAll("time[data-ban-expiry]"))
  if (!expiries.length) return
  const dateTime = new Intl.DateTimeFormat(undefined, {dateStyle: "medium", timeStyle: "short"})
  const relative = new Intl.RelativeTimeFormat(undefined, {numeric: "always"})
  const update = () => {
    let pending = false
    for (const element of expiries) {
      const deadline = new Date(element.dateTime)
      const minutes = Math.ceil((deadline.getTime() - Date.now()) / 60000)
      if (Number.isNaN(minutes)) continue
      const status = minutes > 0 ? relative.format(minutes, "minute") : "awaiting automatic restoration"
      element.textContent = dateTime.format(deadline) + " (" + status + ")"
      pending ||= minutes > 0
    }
    if (pending) setTimeout(update, 30000)
  }
  update()
})

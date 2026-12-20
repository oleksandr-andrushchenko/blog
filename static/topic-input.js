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
    pasteAsTags: !autoSubmit,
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

  tagify.on("input", event => onInput(event.detail.value))
  if (autoSubmit) tagify.on("paste", () => onInput(tagify.DOM.input.textContent))

  function onInput(value) {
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

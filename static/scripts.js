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
    const $btn = $(btn)
    $btn.setButtonLoading()

    try {
      const u = new URL(url, window.location.origin)
      u.searchParams.set("limit", limit)
      const homeFeed = container.hasAttribute("data-home-feed")
      const visited = new Set()
      let fragment, newOffset
      do {
        const offset = btn.dataset.offset
        visited.add(offset)
        u.searchParams.set("offset", offset)
        const resp = await ajaxResponse({url: u.toString(), method: "GET", dataType: "text"})
        if (!resp.ok) {
          console.log(`Request failed with status ${resp.status}`)
          btn.remove()
          return
        }

        const content = await resp.text()
        if (!container.isConnected) return
        fragment = document.createRange().createContextualFragment(content)
        // The last fetched card carries the cursor even if it is already visible.
        newOffset = fragment.lastElementChild?.dataset.offset
        if (!newOffset || visited.has(newOffset)) newOffset = null
        if (!homeFeed) break

        const seen = new Set(Array.from(document.querySelectorAll("[data-home-feed] > [data-article-id]"),
          card => card.dataset.articleId))
        for (const card of fragment.querySelectorAll(".article[data-article-id]")) {
          if (seen.has(card.dataset.articleId)) card.remove()
          else seen.add(card.dataset.articleId)
        }
        if (newOffset) btn.dataset.offset = newOffset
      } while (!fragment.childElementCount && newOffset)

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

      if (!newOffset) {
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

if (typeof Prism !== "undefined") {
  Prism.plugins.autoloader.languages_path = "https://cdn.jsdelivr.net/npm/prismjs@1.x/components/"
  Prism.highlightAll()
}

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

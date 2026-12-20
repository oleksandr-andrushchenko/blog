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
      msgText = await onSuccess(body, data) || successMessage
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

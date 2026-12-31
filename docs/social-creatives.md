# Offline social lesson renderer

Use `scripts/social_creatives.py` to turn reviewed article copy into a local media pack. The script
doesn't connect to a social account, upload files, change bookings, or allocate tracking codes.
Keep editorial inputs and rendered media in ignored `.tmp/` directories. Keep the site's square
avatar in ignored `static/` files. Each build needs a fresh output path.

The workstation needs Python 3, ReportLab with its bundled Vera fonts, and Poppler's `pdftoppm`
on `PATH`. Install ReportLab in a local virtual environment if necessary. The application and
publishing workers don't need these tools.

```sh
python3 scripts/social_creatives.py .tmp/reviewed-lessons.json .tmp/lesson-build \
  --brand Example --avatar static/example-avatar.png
```

## Editorial input

Save a UTF-8 JSON array with one entry per published article. Use its canonical HTTPS URL and
single-line text without links or markup. Write the Telegram introduction as a challenge.
Keep the answer in the poll explanation and the standalone diagram. Check each explanation
against the article and label assumptions in numerical examples.

```json
[
  {
    "url": "https://example.org/@author/cache-expiry",
    "title": "Cache expiry during a price change",
    "topic": "Caching",
    "slides": [
      ["One product.", "Two prices.", "A shopper sees the old price after an update. Which read path served the page?",
        ["split", "Price", "Cache hit", "Old price", "Fresh read", "New price"]],
      ["Trace the", "first read.", "A cache can reuse a value until the entry expires or an update invalidates it.",
        ["flow", "Request", "Look up the product key.", "Hit", "Read the cached price.", "Response", "Return that value."]],
      ["Find the", "stale entry.", "Read the same product through both paths. Compare timestamps and versions.",
        ["compare", "Cache", "Prior version", "Earlier write", "Store", "New version", "Latest write"]],
      ["Choose a", "freshness rule.", "Choose a lifetime that fits the price policy. Recheck the final charge at checkout.",
        ["split", "Read", "Catalog", "Cache", "Checkout", "Verify"]],
      ["Update in", "the right order.", "Evicting a key before committing an update can let another reader cache the old value.",
        ["flow", "Write", "Commit the new price.", "Expire", "Remove the old entry.", "Observe", "Check for stale refills."]],
      ["Verify the", "final price.", "Follow a price change through the catalog and checkout. Include a concurrent read.",
        ["check", "Catalog", "Which version appeared?", "Checkout", "Was the price verified?", "Concurrency", "Did an old read refill the cache?"]]
    ],
    "takeaway": "A cache hit can return an earlier price. Compare versions and verify the final charge at checkout.",
    "pages": [1, 2, 4, 6],
    "captions": {
      "instagram": "One item, two prices. Keep the final checklist for your next cache change.",
      "linkedin": "When can a catalog price lag behind a write? Decide how checkout should handle it.",
      "facebook-page": "A shopper sees one price in the catalog and another in the cart. Where would you look first?",
      "threads": "How long can a catalog price stay stale? Would your answer change at checkout?",
      "x": "Trace the cache hit and the store read separately. Verify the price before charging.",
      "pinterest": "A price cache diagram and a checklist for tracing stale reads.",
      "telegram": "The price changed, but one shopper still sees the previous amount. What could explain it?"
    },
    "quiz": {
      "question": "What can serve an earlier price after a successful write?",
      "options": ["A slow CSS file", "A still-valid cached copy", "A different screen size", "A shorter product name"],
      "correct_index": 1,
      "explanation": "A cache hit can reuse an earlier value. Check the entry version and its expiry time."
    }
  }
]
```

Provide six slides. Each has two headline lines, a short lesson and a diagram array. Use distinct
first lines. The optional `pages` list selects four increasing, one-based slide numbers for LinkedIn
and defaults to the selection above. The standalone image uses slide one's headline and diagram
with `takeaway` or, if omitted, slide four's lesson. The quiz uses four distinct answers and one
zero-based `correct_index`. Allow up to 150 UTF-16 units in the explanation to leave room for
the article link label. The renderer reserves 35 units in addition to the canonical URL on Threads.

| Diagram | String arguments after the diagram name |
| --- | --- |
| `flow`, `check` | Three pairs of heading and detail, numbered or checked |
| `compare` | Left heading and two details, then right heading and two details |
| `fork` | Source, first path and adverse result in orange, second path and successful result in teal |
| `split`, `risk` | Same order as `fork` for two neutral alternatives or two adverse outcomes |
| `race` | First reader, shared resource, second reader, both queries, then both replies before either write |
| `calendar` | Resource, four equally spaced times and two booking names. The bookings span ticks 1–3 and 2–4 |
| `bars` | Unit or scenario, two labels and two positive numeric strings in ascending order |

## Review and handoff

The output contains `manifest.json` and a numbered directory for each article, in input order.
Each manifest entry preserves the URL, title, captions and quiz. It maps `image` to a standalone
JPEG, `slides` to six ordered Instagram JPEGs, and `document` to a four-page LinkedIn PDF with
a suggested title. Every JPEG is 1080 × 1350 pixels and has alt text in the manifest. All file
paths are relative to the manifest's directory. A failed build leaves the output path unused.

Inspect the diagrams, accessible descriptions, answer key and PDF pages before scheduling.
Check the reading order on a phone and verify any dates, quantities and trade-offs against the
article. Match bookings by canonical URL and preserve their timestamps. Use the publisher's
campaign and link handling only when preparing the reviewed post for its destination.

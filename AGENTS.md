# Repository agent instructions

## Working principles

- **Think before coding.** State your assumptions, map the blast radius, and ask when the task is ambiguous.
  Read the surrounding code before changing it.
- **Simplicity first.** Prefer the smallest change that solves the problem. No new abstractions or patterns unless
  the task needs them.
- **Surgical changes.** Touch only what the task requires. Match the surrounding code style. Avoid reformatting or
  refactoring unrelated code.
- **Goal-driven.** Define a verifiable success check up front, then loop until it passes.

## Review and delivery authorization

- Leave changes unstaged and uncommitted for the user to review.
- Staging, commits (including amendments), pushes, merges, rebases, reverts, tags/releases, pull requests,
  deployments, and other publishing actions require an explicit user command for that specific action.
- Implementation requests, passing checks, and guidance about organizing commits do not authorize these actions.
  Authorization for one action does not authorize another; a commit command does not authorize a push.
- Questions about commands (for example, "make deploy-site-files?") request an
  explanation or validation, not execution. Do not treat them as deployment authorization.
- When the user authorizes deployment,
  use `make deployment` (an alias for `make deploy`) for a full deployment, or follow an
  explicitly requested target such as `make deploy`. Use scoped targets such as
  `make deploy-web-lambda`, `make deploy-api-lambda`, `make deploy-img-lambda`, or
  `make deploy-site-files` when only those artifacts need updating. Shared templates,
  API-backed workers, static assets, and infrastructure must ship together when required.
  These command preferences do not replace the explicit authorization rules above.
- Build releases from the intended source through the scoped Make targets. Never patch a previous
  production ZIP. For isolated builds, include the intended ignored `shared/data.json` and verify
  the ZIP-root `data.json` matches it byte for byte without printing either file. Full and scoped uploads
  enforce this with `scripts/verify_packaged_config.py` for web and API ZIPs. Check the changed
  settings on the live site after an authorized deployment.
- CDN cache invalidations must list only the exact paths of specific changed files.
  Never invalidate `/*`, directory wildcards, or an entire distribution. The production
  CDN contains thousands of unrelated assets; preserve their cached copies.
  The legacy wildcard `make drop-cdn-cache` target has been removed; do not restore it.
  Upload authorization does not authorize a separate cache invalidation; obtain an
  explicit instruction for that action, then use only the specific affected paths.

## Committing and deploying alongside unrelated changes

- When the user authorizes committing and deploying only the current task, prefer
  the straightforward stash → isolate → commit → deploy → stash-apply workflow.
  Keep the authorization rules above; this workflow does not itself authorize publishing.
- Coordinate a pause in parallel edits during the swap. Record the starting commit,
  index state, and changed/untracked file contents so restoration can be verified.
  If task changes already share files with unrelated work, save a task-only patch
  outside the stash (for example under ignored `.tmp`) and reverse only that patch
  first. Include new task files in the patch. This leaves only unrelated work to stash
  and avoids restoring untracked task files over files committed during the workflow.
- Use `git stash push --include-untracked` with a descriptive message, record the
  resulting stash commit ID, and verify success and a clean working tree before
  applying the task patch. Do not use `--all`: ignored environment files and local
  configuration must remain available. Stop dependent steps if any command fails.
- Apply only the task patch and inspect the staged diff after staging is authorized.
  Follow the pre-commit testing workflow below and commit only the isolated files and hunks.
- Deploy from that isolated state. For infrastructure-only CloudFormation updates,
  compare the starting template with production, preserve existing stack parameters
  (especially Lambda ZIP keys) and stack tags, and override only intended values.
  Review a change set before executing it; do not blindly run `make deploy-infra`
  when local `.env.prod` values could introduce unrelated updates. Preserve the
  existing template-upload bucket for templates exceeding the inline size limit.
  Review every page of the resolved change set with `--include-property-values`.
  Verify actual before/after properties when code changes cause dependent ARN references to be reevaluated.
- Restore unrelated work with `git stash apply <recorded-stash-id>`, including if
  deployment fails or is blocked. Retain the stash until restoration is verified;
  resolve conflicts without discarding parallel edits. Verify original file contents
  and index state, leaving originally unstaged work unstaged. Restoration can happen
  while AWS finishes deploying once all deployment inputs have been captured and
  uploaded. Verify deployment completion and live behavior before reporting success.

## Change scope and verification

- When committing, split unrelated work into separate commits by logical concern. Include any relevant
  test and documentation changes with the work they cover.
- Keep refactors scoped to the layer being changed. Do not change controllers for template-only work when templates
  can define their own presentation data.
- Prefer existing project functions and framework or library primitives for common behavior. Add dependencies only
  when their value justifies the maintenance and runtime cost.
- Do not rely on wildcard imports or accidental re-exports for new dependencies; import names explicitly and remove
  imports that are not referenced.
- Format updated files consistently with repository conventions and any applicable `.editorconfig`; verify formatting
  before handing off work, including `git diff --check`.
- Add or update tests only when needed, such as when existing coverage misses a regression or an assertion
  must reflect an intentional behavior change. Do not run tests during development or when handing changes
  over for review.
- Before each explicitly authorized commit, run the full repository test suite against the changes intended
  for that commit. Run both `make tests` and `node --test tests/test_*_ui.cjs`. Commit only if both pass.
  If the candidate changes after testing, rerun both commands before committing it.
- `make tests` runs pytest in the isolated `docker-compose.test.yml` stack with its own DynamoDB table. Functional tests
  call the test services through `API_TEST_BASE_URL` and `WEB_TEST_BASE_URL` and use their own database connections for
  fixtures and assertions.
- The isolated test stack mounts tracked `tests/site-config.json` over `shared/data.json` in both Lambdas
  and the test runner. Keep test site settings there rather than relying on ignored local configuration.
- Record useful, durable repository knowledge in this file when work reveals conventions, tooling limitations, or
  build and deployment requirements that will help future changes.

## Syncing changes from sibling projects

- For cross-project checks, syncs and ports, run `python3 scripts/sibling_sync.py`
  for both `../promptcatalog-2` and `../examme` by default. When the user names
  a source, append only its directory name, e.g. `python3 scripts/sibling_sync.py promptcatalog-2`.
  Each destination maintains its own `SOURCES` relative to the repository's parent.
  Preserve the destination's stack and conventions when porting this workflow.
  Read committed changes from local `main` and leave sibling checkouts untouched.
  Review the last 30 days on the first run for each source, then changes since
  its last successful port plus deferred items. Keep snapshots, proposals and
  checkpoints in ignored `.tmp/sibling-sync/`. If a source or its history is
  unavailable, report it without resetting state.
- The script groups matching patches. Review the actual behavior across the
  selected sources and SysDesPro, including follow-up fixes and reversions.
  Group equivalent changes once and retain all relevant source references.
  Use `Ported-from` trailers to trace earlier ports and changes returning to
  their original project. Inspect the diff for new work even when a reference
  matches. Never skip or combine changes solely because they share a reference.
- Apply all three checks before proposing a change and again before porting it.
  - **No regression.** Preserve stronger local behavior, safeguards, usability,
    performance and maintainability. Adapt only the parts that improve quality.
    Skip changes with unresolved regression risks.
  - **A real gap.** Exclude behavior already implemented here, even when the
    code differs. For partial overlaps, consider only the missing improvement.
  - **Concrete value to SysDesPro.** Identify an existing project need,
    how the change addresses it and how to verify the benefit. Skip speculative
    features, cosmetic churn and changes whose benefits do not justify the cost.
  Apply these checks to deferred items too. If nothing qualifies, say so.
- Present a numbered proposal of unique applicable changes with priority,
  description, benefit, risks or dependencies and source commits. Wait for the
  user's approval before editing. Adapt only approved changes to SysDesPro.
  Leave them unstaged and uncommitted unless separately instructed.
- After an approved port succeeds, run `python3 scripts/sibling_sync.py SOURCE --complete SHA`
  for each successfully ported source. Use the full `through` SHA from its
  reviewed snapshot, never a newly resolved tip. Include `--defer SHA` for
  each still-pending source commit, including partially ported commits.
  Do not advance a source on a check, a proposal, an unsuccessful port or
  a run with no approved changes from that source.
- When explicitly asked to commit ports, make one focused commit per independent
  improvement, including its tests and documentation. Combine overlapping
  implementations of the same improvement. Preserve the source subject and
  description when accurate. For partial, adapted or combined ports, describe
  the resulting local behavior, relevant adaptations and scope in the commit
  message. Avoid generic sync titles.
- End each port commit message with a Git trailer block separated by a blank
  line. Use one `Ported-from: Project@SHA` per contributing source commit,
  with the stable project name and full reviewed commit ID. Retain distinct
  upstream trailers relevant to the ported changes, including across multiple
  hops. Exclude unrelated references from partial ports. Verify the trailers
  against the reviewed sources before committing. Original work has no such
  trailer.

## Shared code and Lambda boundaries

- Keep `shared` limited to genuinely shared domain models, persistence primitives, validation, and helpers used by both Lambdas.
- Before adding or keeping a helper in `shared`, search its callers across `api-lambda` and `web-lambda`. If it is used by only one Lambda, place it in that Lambda's module; web-only helpers belong in `web-lambda/web_utils.py`.
- Lambda-specific orchestration, page composition, and presentation-oriented query helpers must remain in the owning Lambda.
- Shared HTML fragments used by both Lambdas belong in `shared/templates/fragments`; keep initial page renders and
  fragments returned by API endpoints consistent.
- Related-article discovery is shared by the initial web page and the API's paginated fragment. Keep source/topic-scoped
  cursors and public-access filtering consistent; never advance past unprocessed batch-read keys.
- Published popular-topic listings use `TAG_COMBOS_BY_RATING` directly. Backfill and verify restored tables before serving traffic.
  Normal popular-topic pages read a page plus lookahead; category intersections use bounded relation batches.
  Maintain relation ordering transactionally on votes, publication, topic/category edits, and erasure cleanup.
  Preserve legacy cursors, deterministic rating/ID ordering, and complete batch reads. OR queries
  retain their existing paths. See `docs/topic-listing-performance.md` for rollout.
- The web Lambda owns page rendering; resource mutations, uploads, and resource API responses belong to the API Lambda.
  Browser scripts should call the configured API URL directly rather than adding web routes that proxy API requests.
- Denormalize small, stable public display fields when they eliminate a concrete read. Keep identity, permissions,
  publication decisions, deletion state, secrets and counters authoritative on their owning records. Display
  snapshots never grant access. Update them on writes and through guarded, resumable propagation. Preview repairs
  before applying them and preserve unrelated timestamps, counters and content.
- Keep category names on article cards. Guard the name when assigning a category and propagate renames through
  the category worker across all article statuses. Use `scripts/backfill_category_snapshots.py` for historical
  labels. Batch current topic and category cards separately when rendering their descriptions, counts or covers, preserving
  caller order, missing topic positions and legacy redirects.
- Maintain `SITE / STATISTICS` in the same transactions as publication and directory membership changes.
  Merge deltas into one update per transaction. See README.md for the revision-guarded rollout.
- Load homepage discussions in parallel with the other sections using one descending, projected
  `POST_COMMENTS_BY_CREATED_AT` query, limit three, without hydration or pagination. Only public discussions
  carry `post_comment_pk`. Store commenter identity in `user_id` and `user_username`, article owner identity in
  `post_user_id` and `post_user_slug`, and article details in `post_title` and `comment_post_slug`. Never put
  `post_slug` on comments. Maintain these fields on edits, moderation, publication, profile or ownership changes
  and erasure without changing comment timestamps. Index visibility is eventually consistent.
  Follow the discussion rollout in README.md before deploying the web reader.
- Keep authentication cookies and supporting token logic compatible between the web and API Lambdas.
- New article slugs normalize Unicode and repeated separators and must contain letters or digits. Preserve legacy
  topic and subscription keys during lookups; do not apply new slug normalization to existing keys implicitly.
- Keep the web Lambda dependency footprint minimal to reduce bundle size and cold-start time. Add API-only or
  heavyweight dependencies there only when page rendering or authentication requires them.
- The HTTP Lambda adapter reuses request workers across warm invocations. Offload blocking request work through
  `thread_utils.to_thread` to retain request context and drain each invocation's work before returning. DynamoDB
  sessions, resources, and tables are thread-local. Obtain them in the thread that executes the operation.
- Register application environment settings centrally in `shared/app_config.py` and read them through its accessors or
  `get_config()`. Keep direct environment reads in central configuration or explicit process-bootstrap code.
- Template request state belongs in `template_request` (a `ContextVar`), never in cached Jinja environment globals.
  Pass requests explicitly to error rendering when exception handling can occur after middleware resets the context.

- For managed 404 redirects, match the exact path and raw query before a path-only fallback.
  Exact rules use just their configured destination. Path-only rules forward repeated query values
  before the destination fragment. Keep redirect sources within DynamoDB’s partition key byte limit.
- Keep authenticated pages private and non-cacheable in the web middleware. Reserve full topic
  records for detail pages, editing and data APIs. Initial topic cards and API fragments use the
  same projection including the visible description and cover.

## Authentication redirects

- Login/logout return destinations must be same-origin application pages, never authentication endpoints. Validate
  both the incoming return URL/referrer and the saved `redirect_url` cookie, then clear that cookie after the callback.
  Returning to a login callback reuses a single-use authorization code and causes a repeated Cognito `invalid_grant`.
  Authentication responses use `Cache-Control: no-store`.

## Templates and static assets

- The `dummy-` filename prefix is reserved for local/test assets. Static builds
  must exclude these files at every directory depth while retaining the source
  files under `static` for local fixtures. Uploading a corrected build does not
  remove previously uploaded objects from S3; any production cleanup requires
  an explicit command and must target only the specific affected keys.
- Local fixtures use six tracked UUID-named files under `static` (four WebP images and two MP4 clips),
  listed in `tests/test_dummy_fixtures.py`. Keep fixture references within this set and preserve dimensions
  in image filenames so the existing article cover extractor recognizes them. Static builds exclude UUID assets.
- Keep each site's logo, covers, avatars, favicons, Apple icon, manifest and manifest icons
  in ignored `static` files. Never force-add these assets or put a site's colors or cache
  version in shared templates. Configure them in ignored `shared/data.json` as described in
  README.md. Test configuration uses independent example filenames.
  Include the intended site's ignored assets in isolated static builds and verify the upload
  list. Save a separate copy of the artwork before changing checkouts.

- Store layouts and page templates in the owning Lambda's templates root; store reusable partial HTML templates in
  `fragments`.
- Build internal links with named route helpers (`url(...)`, `article_url(...)`, etc.). Append section fragments to a
  generated endpoint URL rather than using bare fragment-only links.
- Serve web assets and store web uploads under the repository-level `static` directory, exposed at `/static`.
- When changing `static/styles.css`, increment `CSS_CACHE_COUNTER` in `.env.prod`; when changing
  `static/scripts.js`, `forms.js`, `topic-input.js`, or `notifications.js`, increment `JS_CACHE_COUNTER` in `.env.prod`.
- Use Bootstrap `bg-primary-subtle` for homepage and creator page jumbotrons and profile support cards.
  Use `bg-light` on sidebar cards, including article support. Keep a short explanation above support buttons.
  On these backgrounds, use `btn-dark` for primary and support actions and `btn-secondary` for secondary actions.
- Prefer native Bootstrap classes and components for UI changes; avoid modifying `static/styles.css` unless the requirement cannot be implemented cleanly with Bootstrap.
- Generate responsive Bootstrap grid sizes with the Jinja `row_classes` and `col_classes` filters rather than
  hardcoding `row-cols-*` or sized `col-*` classes. Plain `row` and `col` may remain when no sizes are specified.
  `col_classes` includes the base `col` class; use `"def": 12` when a responsive column must stack at full width.
- Use Bootstrap `g-2` on every article card grid marked with `data-article-grid`.
- Opt public templates into page integrations via `integrations`. Keep private and unpublished views excluded.
  On eligible production pages, load Google Analytics once at low priority and masked Clarity at idle by
  default. Respect saved refusals, Global Privacy Control and unavailable storage. Keep separate choices
  for visits, recordings and advertising in the cookie card and footer preferences. Never signal a grant
  from defaults or an advertising refusal. Require opt-in before requesting ads and keep Google's consent
  flow separate. Keep one horizontal ad per populated page, outside paginated fragments.
  See README.md for verification, placement and configuration.
- Bootstrap and Bootstrap Icons are loaded centrally in `web-lambda/templates/layout.html`.
- Rebuild the Bootstrap Icons subset with `scripts/build_bootstrap_icons.py` when introducing icons. Include
  dynamic icon names in its inputs and keep the generated CSS, WOFF2, and preload fragment together.
- Optional `fonts.body` and `fonts.headings` use local Rethink Sans or Google Fonts for other families. Empty settings retain
  Bootstrap defaults and make no font requests; keep typography out of hardcoded styles.
- Do not underline non-link headings. Apply link decoration to anchors rather than heading containers.
- Use Bootstrap borders on article, category and topic H1 panels. Place collection browsing links below their
  lists and pagination controls. Homepage article feeds use independent manual pagination. Allow the same
  article in both latest and popular results, including on subsequent pages.
- Add a short, muted paragraph below a public section heading only when it explains something the heading
  and controls do not convey. Keep `mb-0` on the heading and action row when a paragraph follows.
  Otherwise put the spacing on the heading or its action row.
- Define article listing breadcrumbs once in the template and reuse them for navigation and structured metadata.
  Preserve configured display-name casing. Collection pagination uses buttons and API fragments, never crawlable
  next-page anchors. Exclude pagination offsets from canonical and social URLs, and validate incoming cursors before
  querying persistence so malformed API offsets return 422 instead of 500. Web GET/HEAD requests containing
  `offset` redirect to the same URL without that parameter before page rendering or legacy redirects; preserve other
  query parameters, including repeated filters. Pagination belongs only to API endpoints.
- Article comment links use `get_article_comments(..., focus=...)`. Start the descending page at an
  existing target and use the normal cursor for older comments. Missing targets show the latest page.
- Guest article reactions link to login with the current path and query as the return destination. Keep donation links
  public in the article sidebar directly after the author section. Render other article actions once in the compact
  article-controls group.
- External HTTP(S) links must include `rel="nofollow"`; preserve `noopener noreferrer` when present, including on
  user links, references, configured social links, and sharing controls.
- Form validation uses explicit `handleFormSubmit` / JustValidate rules, never native HTML constraints or
  `checkValidity` / `reportValidity`. Keep API validation authoritative. Register dynamic creator fields with the
  returned validator instance and remove their rules when controls are removed or disabled.
- Keep `static/scripts.js` limited to JavaScript reused across pages. Put page-specific scripts in their owning template
  and initialize them after dependencies are available, using `DOMContentLoaded` for dependencies loaded with `defer`.
- Homepage article autocomplete lives in `web-lambda/templates/fragments/article-search.html`.
  Reuse the existing category context and published-only topic API; preserve returned legacy/Unicode topic
  keys when navigating. Finder behavior is covered by `tests/test_home_search_ui.cjs`.
- Listing filter toolbars use the shared `filter-toolbar`, `filter-fields`, and `filter-controls`
  classes with borderless, unpadded containers and the same responsive collapse behavior.
- Topic directory prefix search lives in `web-lambda/templates/fragments/topic-search.html` and uses the
  API topic fragment directly. Keep normalized prefixes, stale-request guards, and pagination replacement consistent.
  The directory defaults to alphabetical order. Existing newest-first URLs and cursors remain valid.
  Prefix search is covered by `tests/test_topic_search_ui.cjs`.
- Keep Topics A–Z crawlable without pagination or JavaScript. Read only names and existing topic keys
  from `TAGS_BY_TYPE_NAME`, group by display name, and preserve legacy keys in guide links.
- Category directory prefix search uses the shared category cards and a private, no-store API fragment. Match
  display names or slugs case-insensitively, and preserve the selected sort when clearing a prefix. Popularity
  orders by published article count with alphabetical ties. Filtered directory pages use the unfiltered canonical URL.
- Article social metadata falls back from its own cover to its category cover, then the site image.
- Article listing category controls load the category catalog for their options. Omit an empty
  category on form serialization; it is not a valid slug. Filter behavior is covered by `tests/test_article_filters_ui.cjs`.
- Initialize Masonry through `data-masonry-options` rather than its `data-masonry` auto-initialization; keep initial and
  dynamically appended cards covered by shared relayout behavior.

## Article creation and revision

- Before planning, creating, rewriting, or revising any article or draft, read
  [docs/article-creation-rules.md](docs/article-creation-rules.md) in full and follow its rules.
  It is the central reference for article planning, editorial guidance, source prompts, metadata, application saves,
  and verification. Maintain article-creation knowledge there rather than duplicating it in this file.
- Draft creation and revision do not authorize publication, social sharing, deployment, or commits.

## Maintenance and import scripts

- Production configuration records use `/sysdespro/prod/KEY` in Parameter Store and
  `sysdespro/prod/KEY` in legacy Secrets Manager. Secure-mode bootstraps use standard SecureString
  under the parameter prefix; use `scripts/secure_parameters.py` for the verified migration. Use
  `scripts/production_config.py relocate` only for legacy bootstraps
  through `scripts-production` to review prefix changes, then an explicitly authorized
  `--apply` to copy, verify, and switch the bootstrap. Old records remain for separate cleanup.
- Run production maintenance and import commands through `scripts-production` in
  `docker-compose.scripts.production.yml`. Default new maintenance commands to a read-only dry run and require explicit
  `--apply` for writes.
- When production script configuration omits `DYNAMODB_TABLE`, resolve it from the deployed stack's
  `DynamoDbTableName` output during explicit process bootstrap before application access. Do not guess the table name
  or persist a local override of authoritative production settings.
- Assign reviewed category illustrations with `python scripts/set_category_images.py PATH_TO_REVIEWED_ASSIGNMENTS.json
  --user-id USER_ID` through that service. Review the default dry-run output before adding `--apply`. Export reviewed
  replacements with `--write-plan` and preview with `--apply-plan` before authorizing writes. Plans bind the previous
  cover, source hash, upload filename, and storage target. Preserve previous covers, verify public bytes, and guard
  the reference update atomically. Production resolves the deployed SiteBucket if no bucket is configured.
- Reuse application services and persistence helpers so imports preserve validation, counters, side effects, and domain
  invariants. Search for an existing operation before adding direct DynamoDB, S3, or filesystem writes; reserve direct
  writes for explicitly scoped migrations, repairs, or metadata that existing services cannot express.
- For independent source items, process each through planning, application, and result reporting before advancing.
  Do not collect or preflight the entire run before applying writes unless the task requires atomic batch behavior.
  Make reruns skip completed items and resume interrupted work; mark completion only after successful writes or an
  intentional terminal skip during `--apply`, never during dry runs.
- Isolate independent item failures, report source identity, exception type, and reason, and leave failures retryable.
  Include parsing, media preparation, DTO validation, and application writes in the item-level error boundary.
  Continue other items, report success/skip/error totals, and exit nonzero if any failed. Stop immediately for invalid
  configuration, authentication, permission, policy, exhausted quota, or sustained rate limits.
- Check stable source IDs and completion state before expensive requests or processing. Keep checkpoints in ignored,
  host-mounted paths so they survive container recreation. Use the same canonical source identifier for live imports
  and backfills from persisted source URLs. Backfill completion state through existing application helpers,
  incrementally and with dry-run as the default.
- Use stdout for structured dry-run review: print one record per item with the complete source item under `input` and
  complete DTO/service arguments, intended action, and publication intent under `output`. Do not emit separate candidate
  and outcome records for the same dry-run item or create extra review manifests unless requested.
- Persist only source metadata needed for provenance, attribution, rerun matching, or application behavior. Keep raw
  records and volatile operational data in review output rather than domain records.
- Track reusable importer code in Git; ignore exports, downloaded media, caches, checkpoints, and generated state.
  Store generated importer state in ignored `scripts/importer/` or `.tmp/` paths. Keep reusable application code and
  committed guidance source-neutral.
- Use official APIs for external providers and respect permissions, terms, pagination, quotas, and rate-limit headers.
  Honor `Retry-After`, use conservative concurrency and bounded exponential backoff with jitter only for retryable
  failures, and rely on resumability rather than aggressive retries. Do not bypass access restrictions through scraping,
  client spoofing, or credential/proxy rotation.
- For publication-time windows, make `--since` inclusive and `--until` exclusive, enforcing source timestamps locally.
  Successful-item limits exclude skipped and failed items.
- When adding LLM-backed importers, keep deterministic filtering, deduplication, ordering, field parsing, media handling,
  defaults, DTO validation, persistence, and rerun handling in code. Send only source text and the minimal context needed
  for semantic decisions; omit raw API envelopes and fields the script can compute.
- Prefer one structured LLM call per viable source item that can return either a skip decision or the complete semantic
  result. Reuse that result throughout the item, and avoid model calls for completed or deterministically rejected items.
- After DynamoDB schema/index changes, use `make recreate-local-dynamodb` to recreate the persistent local table.
  Local AWS CLI commands default to `us-west-2`.

## Telegram publishing and profile settings

- Keep Telegram publishing separate from Telegram logging. Publisher credentials belong only to the API Lambda;
  register `TELEGRAM_PUBLISHER_BOT_TOKEN` and `TELEGRAM_PUBLISHER_WEBHOOK_SECRET` in central configuration and deployment.
- Only the active account owner may manage their channel connection. Keep onboarding nonces hashed, expiring, and
  transactionally bound to pending sessions and Telegram user IDs. Keep webhook secret verification and current
  channel posting permission checks for both the user and bot before sharing.
- Sharing is an explicit user action on a published article. Post only title, category, preview, canonical URL,
  and the connected account/channel follow footer;
  escape Telegram HTML and respect its visible UTF-16 text limit. Keep provider errors free of bot tokens.
- Run webhook setup through scripts-production with `API_BASE_URL`; `scripts/configure_telegram_webhook.py` defaults
  to a redacted dry run and requires `--apply` to register. Registration and deployment require explicit authorization.
- Profile integration sections use the API connection status `configured` flag for visibility. Hide the Integrations
  tab when none are configured; failed availability checks must not reveal provider names or settings. Keep provider
  secrets API-owned; do not copy credentials into the web Lambda to decide which settings to show.
- Provider connect buttons use `btn-light` while disconnected and `btn-dark` when connected; reset the style
  after a successful disconnect. Connect-login-method, Add support link, and Add crypto wallet buttons
  use `btn-light`. Connection controls are covered by `tests/test_integration_controls_ui.cjs`.
- Profile tabs share one profile save button; Telegram connections are saved separately through the API. Preserve
  hash-based tab selection and reveal invalid fields in hidden tabs before focusing them.

## User identity

- Provider usernames are authentication metadata, never fallback public slugs. Generated signup slugs must fit the
  same 30-character limit as profile edits.

## Activity logging

- Put canonical resource URLs in `logger.info`'s `extra={"context": ...}` when the request is available.
  Comments link to their rendered anchor; categories and topic subscriptions link to matching article collections.
  Pass requests explicitly rather than relying on template context. Request-free callers retain identifier context;
  do not invent public links for resources without a public page or move success logs before persistence.

## Account email notifications

- Enable notifications for private messages, article status changes, matching interests and article comments
  by default. Leave profile and article reactions, shares and bookmarks off by default. Use the `User` defaults
  and the same stored fields for profile reads and delivery guards, including `notify_tag_articles` for topic matches.
  Deliver status emails only for actual manual status changes and reaction emails only for newly created reactions.
  Skip self reactions and inactive recipients.
- Request-free scripts resolve notification links through canonical route metadata and configured base URLs.
- Send account emails after successful persistence through the API's `email_service`; delivery failures must not fail
  the committed action. Topic subscription emails honor `notify_topic_articles`. Development emails are saved as `.eml`.


## Sharing and creator support

- Personal account publishing is owner-only. Active users with the relevant project publishing permission may
  publish any published article to project accounts. Persist `telegram_shared_at` and `threads_shared_at` only
  after confirmed remote
  success, without changing article timestamps or publication indexes. History write failures must preserve remote
  success. Never automatically repeat uncertain publishing requests; keep browser retries disabled until the owner
  checks the destination. Attach only the article cover, never the full article body.
- Threads OAuth credentials and encrypted tokens remain API-owned. Redact callback queries from request and referrer
  access logs. Continuations are encrypted and bound to the account, article, and connection session.
- Support-link navigation uses same-origin POST forms. The web Lambda sends signed, short-lived click notifications
  to the API; persistence stays API-owned. Guard link-list edits against concurrent click increments. Existing BMC
  links remain compatible. `support_providers: null` inherits category-aware profile defaults; `[]` hides them all.
  Legacy support links default to all articles and stay visible on profiles; per-link profile visibility is independent.
- Optional watermarks apply only through `upload-article-image`, used by the article editor. Generic uploads stay
  unmarked. Save originals before publishing branded bytes, outside the public static directory or in the separate
  private originals bucket. Preserve animated files.
- Use the shared article, category, topic, user and static page eligibility functions for both robots metadata
  and sitemap generation. Keep web copy in the web Lambda and sitemap traversal in `api-lambda/sitemap_generation.py`.
- Sitemap generation returns 202 and runs in `sitemap_handler.handler`. Its worker shares the API artifact; refreshing
  that worker after API bundle changes requires an explicitly authorized infrastructure update.
  Keep the index and numbered XML parts on the five-minute CloudFront policy with browser revalidation.
- Google sitemap submission uses the Search Console Domain property configured by
  `GOOGLE_SEARCH_CONSOLE_SITE_URL` in production because the sitemap is served on the static subdomain.
  A successful OAuth token exchange does not establish property access. For a submission 403,
  check `sites.get` with the worker's service account. A property owner must grant the service account
  Full access if Google reports `siteUnverifiedUser`. Check `sitemaps.get` after submission to confirm registration.


## Engagement statistics and feedback

- Guard reaction updates/deletes against the previously read action. Handle both raw botocore `ClientError` and
  wrapped `DynamoDBTransactionError` cancellation reasons; stale transitions return 409. Do not repeat uncertain
  writes. Merge directional counter changes into existing user transactions so each item is updated only once.
- Keep confirmed `telegram_publish` / `threads_publish` counts separate from `*_share_click` counts. Durable
  `POST_SHARE#<article_id>` event markers deduplicate provider IDs (Telegram includes the channel ID) or client UUIDs.
  Never record incomplete or uncertain provider responses as confirmed shares. Persistence failures must preserve
  remote success and must not encourage a duplicate post.
- Comment and share emails honor independent preferences, skip self-notifications
  and inactive recipients, and run after persistence. Detailed profile statistics are rendered only for the owner.
- Historical engagement repairs use `scripts/rebuild_engagement_statistics.py` through scripts-production, dry-run
  by default and `--apply` for guarded metadata writes. The backfill checks both engagement revision and update time
  so scans cannot overwrite concurrent activity. It does not reconstruct historical sharing from saved timestamps.
- Feedback and attribution reporting use escaped, bounded contact-form prefills. New page sections belong in their
  own fragments. Functional HTTP tests route new API paths through `_is_api_request` in `tests/test_utils.py`.


## Cognito Apple sign-in and profile forms

- Optional Apple sign-in is enabled by `AppleCredentialsSecretArn` in CloudFormation, wired from
  `APPLE_CREDENTIALS_SECRET_ARN` in the deployment environment. Resolve Apple key material directly from Secrets
  Manager into Cognito; do not pass it to Lambdas or commit it. Empty configuration retains existing providers.
- Omit unchanged usernames from profile form requests so display-name edits do not trigger legacy username
  validation. Preserve actual username edits and the existing support-link prepareData behavior.
- Support-link POSTs return non-cacheable HTTP 303 redirects with the existing origin, prefetch, and referrer-policy
  checks. Keep background API click notification independent of navigation and omit noreferrer on POST forms.
- Publishing controls render once in `fragments/article-sharing.html`, before related articles.
  Use nonsecret web capability flags for Telegram, Threads, and LinkedIn. Unavailable providers have disabled
  light buttons without API actions; available but unconnected providers use `btn-light` connection links,
  and connected providers use dark share buttons. Preserve semantic publishing outcome colors.
  Keep connection, prior-share, processing, and uncertain states; uncertain writes must never auto-retry.

- Only saved `support_links` are rendered. Use `scripts/migrate_support_links.py` to convert
  historical `bmc_username` records before serving a restored table. An explicit list, including
  an empty one, always takes precedence.

## Connected login identities

- Resolve authentication through saved issuer/subject mappings only; never merge accounts by email. Preserve
  `origin_iss` in session cookies, and omit email index attributes when no email is supplied.
- Login connections are an explicit active-owner API flow in `login_link_service.py`. Bind pending state to the
  authenticated session, browser cookie, PKCE verifier, and nonce; claim callbacks once before exchanging codes.
  Atomically associate only unassigned identities, guarded against replacement attempts and account bans.
- Verify Cognito ID-token signatures, issuer, audience, expiry, nonce, and optional access-token hashes through
  `shared/cognito_auth.py`. Pass the exchanged access token to verification; never disable `at_hash` validation.
- Redact login/logout, login-link, and Threads callback queries from request and referrer logs.
- Ship web/API code with the Cognito callback and API environment configuration together. Infrastructure deployment
  uses the existing code bucket with the `cloudformation` prefix to support templates larger than 51,200 bytes.
- The test runner explicitly sets both `DYNAMODB_TABLE` and `TEST_DYNAMODB_TABLE` to `app_test`.
- Main-site HTTPS redirects use a separate, uncached CloudFront distribution. Deploy the certificate stack in
  `us-east-1` before the main stack so `WebCertificateArn` is available; see `docs/https-redirect.md`.

## Removed integrations

- Medium connection and publishing support was removed because its API no longer accepts new integrations.
  Do not restore token entry, publishing routes, or deployment credentials for it. Legacy stored attributes
  and share records may remain in DynamoDB and must not prevent loading users or articles.

## LinkedIn publishing

- LinkedIn Company Pages use the existing app and a separate scope request when
  `linkedin_page_publisher_enabled` is true. Recheck administrator access on selection, preserve
  the prior destination until confirmation, and bind the encrypted credential to its destination type.
- LinkedIn connects personal accounts through API-owned OAuth2 using `openid profile w_member_social`.
  The app requires Share on LinkedIn and Sign In with LinkedIn using OpenID Connect products. Keep
  client credentials, encrypted tokens, and `LINKEDIN_API_VERSION` API-owned. The callback is
  `/integrations/linkedin/callback`; redact its query and referrers in access logs.
- Bind consent to the active owner, browser cookie, and authenticated session; claim callbacks once
  before exchanging codes. Retain guards against replaced or disconnected attempts and account bans.
- Publish only title, category, public preview, and the canonical article link through the current
  Posts API. This creates a public feed link post without a thumbnail, not a native long-form article.
  Count `linkedin_publish` separately from `linkedin_share_click`; only a confirmed 201 with a valid
  post URN updates share history. Preserve remote success on history failures; never retry uncertain
  publishing requests. Expired or revoked tokens require reconnection.

## Facebook Page publishing

- Ported from PromptCatalog `95963f8` and `197725d`. An active administrator with
  `manage-facebook-page` manages the site Page in Utils and can share any published article.
  Keep Facebook Page publishing separate from Cognito Facebook login.
- Keep the Meta app secret and encryption key API-owned and classified as encrypted production
  settings. Bind OAuth and selection to the authenticated session, and redact callback queries
  and referrers. Erasure must conditionally remove the Page pointer without deleting a replacement.
- Share only the article title, public preview, canonical URL, category/topic hashtags and optional
  cover. Record confirmed `facebook_publish` independently of `facebook_share_click`. Keep receipts
  guarded and preserve remote success when local history fails. See [Facebook Page publishing](docs/facebook-page-integration.md).
  The UI is covered by `tests/test_facebook_page_ui.cjs`.

## Background work, erasure, and worktrees

- `background_handler.handler` dispatches profile sync, creator clicks, account deletion, moderation, and deletion recovery.
  It shares the API ZIP but has its own Lambda. API, web, worker, and infrastructure updates ship together only
  after explicit deployment authorization. Local services use bounded thread pools.
- Banned sessions can read the public catalog, sign out, and request account deletion. Private pages, account activity,
  and mutations remain guarded. Temporary bans store UTC millisecond deadlines and opaque schedule IDs. The expiry
  worker verifies the current schedule, deadline, and account state before restoring access. Keep moderation emails
  in the status transaction and dispatch them from a keys-only DynamoDB stream. Claims prevent duplicate SES sends.
- The private erasure status page can requeue the same durable job through a JSON request. Preserve the scheduled
  recovery rule, throttle repeated manual retries, and exclude bearer codes from request URLs and logs.
- Comment replies keep the parent ID within the same article. Guard the parent at write time, preserve text-only
  legacy comments, and notify eligible parent authors after persistence without duplicating the article owner email.
- Profile saves atomically persist `PROFILE_SYNC` with profile/slug edits. Propagate identities in bounded
  checkpointed transactions; unchanged saves resume interrupted work. Keep content timestamps intact.
- Signed creator click events include a unique `jti`. Authenticate expiry at API receipt, return 202 after
  dispatch, and atomically deduplicate `CREATOR_CLICK#<event-id>` with counters. Keep self-clicks excluded.
- Account deletion is owner-confirmed or provider-signature-verified, with a durable outbox and scheduled
  recovery. Pending erasure invalidates sessions; guard ordinary writes, OAuth completion, and profile sync
  against `deletion_id`. Erasure uses raw guarded persistence to repair counters without notifications.
  Preserve shared/site media; invalidate only exact deleted upload paths. Redact private receipt URLs,
  omit analytics on status pages, and retain only non-identifying completed receipts.
- New worktrees use ignored `.env.test.local` with isolated ports, Compose projects, and databases. Keep
  `.env.test` as a legacy fallback and `.env.test.example` generic. Shared production environment links must
  resolve before updates, and production tooling must take the common lock before rereading settings.

## Private messaging, website notifications, and wallets

- Participant-scoped message reads live in `shared/direct_messages.py`; API-only writes live in
  `direct_message_service.py`. Keep message bodies out of emails, notifications, public activity and logs.
  Stable client UUIDs acknowledge uncertain sends without duplicating them. Blocks in either direction prevent
  new sends. Account deletion erases the entire participant conversation and both inbox/read pointers.
- Website notification history and unread counters commit together. Presence is server-timed and throttled
  to five minutes, with a six-minute online window. Online recipients get website updates; offline recipients
  with an address also get email. Preferences control both channels. Never apply this routing to authentication
  or operator emails. Keep private endpoint responses and errors `private, no-store`.
- Guard message, presence and notification writes against pending account deletion. Presence and unread/read
  updates never change profile `updated_at`, activity, engagement counters or profile synchronization state.
- Crypto wallets are plain receiving addresses with stable IDs, not credentials or payment integrations.
  Validate article selections against its actual owner. `support_wallets: null` inherits category-aware profile
  defaults, while `[]` hides wallets. Profile visibility is independent. Never fabricate connected accounts or keys.
- Article and profile support links and wallet dropdowns share the card in `fragments/creator-support-links.html`.
  `fragments/creator-wallets.html` supplies only the wallet controls, without a separate card or heading. Visible
  wallets alone count as configured support and must not trigger the owner's faded setup preview.
  The empty owner-only preview includes a disabled generic crypto-wallet example without an address, dropdown menu,
  or copy action; never show this example to visitors or alongside configured support controls.
- Use `btn-dark` for forms and main actions, `btn-light` for neutral secondary actions, and
  `btn-primary` sparingly for exceptional emphasis. Preserve success, warning, and danger styles for
  status controls, reactions, publishing outcomes, and destructive actions. Use `btn-light` for neutral buttons
  across templates and JavaScript state changes. Keep status meaning explicit in labels and icons.
  Latest/Popular sort buttons use dark for the active selection and light for inactive choices.
  Article comment submission and replies use small `btn-light` buttons.
  See `docs/examme-ports.md` for source commits, maintenance setup, delivery behavior, and JavaScript regression coverage.
- Category image normalization uses `scripts/normalize_public_images.py` through scripts-production. Review the
  dry run before `--apply`; retain host-mounted checkpoints, preserve prior shared objects, and verify variants
  before replacing references. The script does not register webhooks, invalidate caches, or delete public assets.
- In the shared semicolonless JavaScript, prefix standalone IIFEs with `;` when they follow an expression.
  The notification harness includes a whole-script startup case: testing only the extracted initializer
  misses earlier runtime errors that prevent its DOMContentLoaded handler from registering.

## Article metadata and dropdown controls

- Cards and article pages reuse shared `article-meta.html` for author/date/statistics and `article-badges.html`
  for category/topics; compact cards show one topic plus an overflow count. User metadata lives in shared
  `user-meta.html`; page controls live in owning web fragments. Article `category` remains the slug;
  `category_name` snapshots its display name on creation/category change using the existing validation lookup.
  Card/list fragments must not query categories. Legacy cards use context already available or the slug;
  backfill missing names through `scripts/backfill_article_category_names.py` (dry-run, then explicit `--apply`).
  The guarded backfill preserves existing snapshots, dates, counters, and indexes.
- Article moderation and reporting use owning web template fragments and the shared JSON form helper.
  Rejection reasons remain required by the API. Report submissions use dedicated report endpoints with the
  canonical article URL and a bounded message; do not introduce a web proxy or restore global moderation handlers.
- The shared image fragment accepts independent `caption` and `alt` values. Omitted captions inherit alt;
  explicit empty captions stay empty. Keep both values escaped. See `docs/promptcatalog-presentation-ports.md`.
- Article moderation is covered by `tests/test_article_controls_ui.cjs`. Both report forms are covered by
  `tests/test_user_report_ui.cjs`.

- Profile actions share the wrapping `#user-controls` row. Keep user impression fragments inline
  without vertical margins, including API replacements, and the profile hero overflow visible for dropdowns.
- User status and report dropdowns live in owning web fragments, use explicit shared-form validation,
  and retain moderator/self restrictions. Banning requires a reason; activation clears the saved reason.
  User reports use the dedicated report API, canonical profile URLs with ID fallback, and a 1,000-character
  message budget. These controls are covered by `tests/test_user_status_ui.cjs` and `tests/test_user_report_ui.cjs`.

- Profile calendars must follow every activity query page, including hidden-only pages. Current article/comment
  counters cannot establish whether historical activity exists. Limit recent entries separately from calendar totals.
- User/article reports use `POST /users/{user_id}/report` and `POST /articles/{article_id}/report`. Persist contact
  target IDs and cumulative report counters atomically, guard visibility/existence/erasure, reject self-reports
  including administrators, and preserve content dates. Never infer counters from historical contact text.
  Report Details fields are named `message` for inline backend validation; load the validation asset on both pages.
  Keep detailed engagement metadata owner-only and operator notifications after successful persistence.

## AWS-backed production configuration

- Production configuration migration is implemented in `scripts/production_config.py`; see
  `docs/production-configuration.md`, `docs/secure-parameters.md` and `.env.prod.example`. With
  `PROD_SECRET_STORE=ssm`, each application credential has its own standard SSM SecureString; each nonsecret
  setting has its own SSM String parameter. An absent selector retains the legacy Secrets Manager reader.
  Never bundle values into aggregate JSON records.
  Classify new keys explicitly; never infer sensitivity from names or store unreviewed credentials in plaintext parameters.
- Resolve current records by name under the shared production lock. Make receives only nonsecret settings;
  the deployment helper sends raw CloudFormation parameter values through a memory-only descriptor, never argv or disk files.
  Do not pin versions or add refresh markers. Application startup remains environment-only; do not add runtime
  store calls or automatic refresh. Store updates require explicit deployment.
- Production scripts bootstrap credentials after container startup; keep raw values out of Docker Config.Env,
  argv, generated env/build files and logs. Their shared lock covers configuration loading; commands then
  run from that snapshot after releasing it. Worktrees use `PROD_CONFIG_DIR`
  and `PROD_CONFIG_FILENAME` to mount the resolved main bootstrap directory. Older checkouts require the loader.
- The migration runs through scripts-production, defaults to a redacted dry run, and requires an explicit command
  for `--apply`. Read back all individual records before replacing the local file; preserve existing keys,
  artifact timestamps, cache counters and worktree symlinks. Never regenerate signing/encryption keys or overwrite different records.
  Migration does not authorize deployment, commits, pushes, webhook changes or cache invalidation.

- The shared production lock lives beside the resolved bootstrap as `.production-deploy.lock`, outside `.tmp`.
  Build and clean targets remove Lambda vendor directories; never place the common lock inside those directories.
- Production Compose must mount bootstrap directories, not `.env.prod` as an individual file. A file bind mount
  prevents atomic bootstrap replacement even when migration uses another directory alias of the same file.

- Make only consumes nonsecret owner/stage/domain/zone deployment settings; application values and asset counters
  belong to `production_config.py`. Build cleanup must preserve unrelated `.tmp` checkpoints and importer state.
- Resolve `CONTACT_EMAIL` at deployment for the web and mail stacks. Use `.env` and the test environment
  file for local and test mailboxes. Keep the address out of site JSON. Only the isolated mail deployment
  decrypts `CONTACT_FORWARD_TO`. Keep the forwarding target out of site data, site deployments and application logs.

## November 2026 PromptCatalog ports

- The monthly review through sibling `851fc6d` is recorded in
  `docs/promptcatalog-ports-2026-11.md`, including applicable ports, exclusions, and rollout requirements.
- Shared JSON body parsing uses `read_json_body`: malformed/non-object/invalid-encoding input returns 422.
  Request diagnostics are allowlisted and contain byte counts and parse positions, never body text or credentials.
- Production scripts hold the shared lock only while loading their configuration snapshot, then release it
  before execution and clear `PRODUCTION_LOCK_HELD`. Deployments retain their full-operation lock. An omitted
  `SES_FROM_EMAIL` defaults to `no-reply@DOMAIN_NAME`; explicit script configuration is preserved.
- Activity calendars use UTC daily/type counters. New writes are API-owned in `activity_service.py` and
  share their caller's guarded transaction. Calendar reads include verified historical day counters.
  On restored tables, migrate raw history with `scripts/migrate_activity_counters.py` before serving traffic.
  Migration is dry-run by default; activation verifies staged totals, and detail pruning is separately opt-in.
- Article bookmarks are private account records with public aggregate totals. Web detail/private lists render
  state on the server; public lists never fetch membership. Mutations, revisions, pointers, and totals commit
  together. Notifications are anonymous to authors and honor `notify_article_bookmarks`.
  Erasure removes reverse references, repairs surviving totals, and advances notification revisions.
- Sign-in handoffs use `shared/login_flow.py` with state, nonce, PKCE, browser binding, single-use claims,
  and session-bound continuations. Finish only explicit guest actions through the API, atomically consuming
  their continuation. Desired-state reactions never toggle an existing matching reaction. Preserve active-account
  and pending-erasure guards. Return URLs stay same-origin, ASCII-safe, cursor-free, and outside auth pages.
  DynamoDB TTL is cleanup only; every handoff checks expiration explicitly.
- Guest comment drafts stay in tab-scoped IndexedDB with a 15-minute lifetime, are restored for review,
  and are removed after a successful post. Never post restored text automatically. `static/comment-draft.js`
  must remain tracked despite the static-directory ignore rule.
- Integration visibility preferences are owner-only profile fields. Public provider identities are allowlisted,
  opt-in snapshots, never raw connection records; public pages must not query credential records. Provider cards
  remain hidden until their API status confirms availability. Keep LinkedIn's existing controls alongside new providers.
- Pinterest OAuth/token/board/publishing operations remain API-owned. Publish only a public article cover,
  title, preview, and canonical URL through an explicit active-owner action. Keep UUID receipts for uncertain
  requests and never retry automatically. `PINTEREST_*` credentials stay out of the web Lambda; public website
  `SITE_*` social URLs are independent of connections and publishing credentials.
- Isolated Python test services load `tests/support/sitecustomize.py` before application imports. Real
  external transports must be mocked. The test network has no public egress, and the shared audit log makes
  even caught outbound attempts fail the suite.

- Use Topics in application types, links, endpoints, route names, and request fields. Canonical routes use
  `/topics` and `/topic-subscriptions`. Legacy paths redirect with 308. Older requests and cursors remain
  readable, and the storage boundary preserves existing DynamoDB field names and keys.
  Build an article returned directly after creation from its serialized DynamoDB item so publication guards
  compare the same topic list that was written.


## Catalog descriptions and page metadata

- Topic cards share one fragment across the homepage, directory, and API pagination/search.
  Show the edit link only to active users with read and update permissions, and serve API topic
  fragments with `Cache-Control: private, no-store`. Category and topic editors share a web-owned
  form. Register cover validation only for replacement and submit empty copy as empty strings.
  New guides use `/new-topic` and `/new-category` to leave existing detail slugs available.
  Create zero-count guides and increment directory totals together. Preserve topic redirects and
  existing guides when the first article is published.

- Topics retain compatibility with legacy URLs and keep their existing persistence keys. Topics and categories have separate optional
  plain-text `description` and `meta_description` fields (at most 1,000 characters); old records default
  to empty fields. Visible descriptions belong below collection H1s, while search summaries feed metadata.
- Category and topic detail pages live at `/categories/{slug}` and `/topics/{slug}`. Directory cards and article
  badges link to the details. Preserve article archive filters in canonical URLs. Popular uses the Latest
  canonical only for a complete public collection that fits on one default page. Keep the sitemap in sync.
  Detail pages and their sitemap entries share the three-published-article threshold. Related entities come from bounded,
  currently published article previews.
- Detail guides store optional search titles, long descriptions, use cases, engineering tips, FAQ entries,
  resource links, and official websites. Keep editable guides plain text, validate HTTP(S) URLs, and use
  `--guides` to include the optional fields in reviewed catalog metadata plans.
- Call a dedicated metadata generator for each page. Keep independent entity reads in separate
  functions and run them concurrently in web controllers.
- Web-owned page metadata composes existing article previews and profile headline/about values; do not
  add duplicate stored description fields to articles/users. Do not use a single-entity search summary
  for a topic/category intersection.
- Catalog metadata backfills use `scripts/enrich_catalog_descriptions.py` through `scripts-production`.
  Export authoring context, review copy, then preview `--apply-plan`; writes additionally require `--apply`.
  Compare saved name and copy atomically, preserve timestamps/counters, and keep review plans in ignored `.tmp`.

- Local dummy fixtures seed both catalog copy fields through category/topic services. Keep all fixture
  topics and categories covered so SEO previews exercise visible and search descriptions independently.
- Use `FIXTURE_SEED` on a fresh local table to reproduce fixture choices. Keep the default fixture volume
  above two 40-card homepage feeds so both can exercise pagination.
- The Distributed Systems category and Event-Driven topic fixtures exercise every optional guide field,
  cover images from the tracked fixture set, and the published-article threshold for indexing.
- Preserve complete metadata summaries in the layout; do not reintroduce a hard character truncation.
  Search-title count prefixes may use known public entity totals above 15, never page sizes, intersection
  totals inferred from one filter, or published totals on private-status views.

## Encrypted parameter migration

- Ported from PromptCatalog `97f6dd0`. Run `scripts/secure_parameters.py` through scripts-production,
  preview first, then an explicitly authorized `--apply`. Hold the shared production lock; preflight all
  copies, verify decrypted values, Standard tier and ownership tags, then compare complete source/destination
  snapshots before atomically switching the bootstrap. Preserve key values and custom KMS keys.
- Keep Apple, Facebook and Search Console documents and Cognito-generated credentials in their current
  provider/CloudFormation ownership. Reject rotating, replicated, retiring or provider/stack-owned scalar
  sources for separate review. Never fall back to legacy secrets after secure cutover.
- Copy the current production loader, lock and secure-parameter helper into new worktrees; upgrade all
  existing readers sharing a bootstrap before cutover. Legacy prefix relocation rejects secure-mode files.
- Retain source secrets until exact names/ARNs, lifecycle and current value equality have been reviewed.
  Cleanup requires a separate explicit command, exact records only, and a 30-day recovery window; never
  force-delete. Migration alone does not authorize deployment or publishing.

## Project social publishing

- Project Telegram, Threads, Pinterest, LinkedIn, Instagram, TikTok, and X connections are managed in Utils by active
  accounts with `manage-project-social` and `utils`. Those permissions also allow sharing any published article.
  Facebook Page management retains its existing permission. Personal integrations and public follow links are separate.
- Project OAuth credentials stay API-owned. Bind callbacks to the operator, auth cookie, browser binding, and
  current connection revision. Redact callback queries and referrers. Account erasure guards against deleting
  a replacement connection. Publish receipts claim each step before the provider call, and uncertain results
  never trigger an automatic retry. Confirmed project counts and history stay independent of personal shares.
  Validate provider post URLs on write, read and logging. Keep the confirmation when the link is unusable.
  After explicit credential rejection, recheck the same destination and retry only the rejected operation
  once for supported providers. Keep LinkedIn refresh proactive.
- Instagram cover conversion stages only the article cover under `project-publishing/` in the private originals
  bucket. Keep the scoped lifecycle rule and short-lived read URL. See [Project social accounts](docs/project-social-integrations.md).
- YouTube uploads belong only in Utils. Use the project OAuth callback with read and upload scopes.
  Keep YouTube credentials in the API and background worker. Enforce the configured channel ID on connect,
  read and upload. Stage reviewed MP4s privately under `project-publishing/youtube/`. Claim each attempt
  once and check status after ambiguous submissions. Keep YouTube out of article sharing, personal
  integrations and scheduling. See [Project social accounts](docs/project-social-integrations.md).
- Keep scheduling limited to project publishers other than TikTok. The API background worker needs the
  scheduler role and the same provider configuration as the API for scheduled destinations. Keep credentials
  out of the web Lambda. Preserve connection and job revision guards and require explicit TikTok review.
  Hold scheduled Pins with missing or changed boards for cancellation and rebooking. Keep uncertain
  attempts under review and never rearm either state when scheduling settings change.
- Scheduled project posts may use reviewed, content-addressed lessons from
  [the social publishing workflow](docs/project-social-integrations.md). Keep them on the reservation,
  independent of the article cover and personal shares. Preserve the media on caption edits, and record
  campaign measurements only for confirmed publications. LinkedIn documents and X bookings use the
  native schedulers. Never create a second queue for the same account.
- Generated drafts carry reviewed `topic_details` for new topics until publication. Keep metadata creation
  atomic with the topic counters. See [article creation rules](docs/article-creation-rules.md).

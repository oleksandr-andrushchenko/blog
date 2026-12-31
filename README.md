# Blog

## Prerequisites

- docker & docker compose have to be installed
- AWS account
- AWS CLI installed and configured
    - You should have these files: `~/.aws/credentials` and `~/.aws/config`

## Article creation

Read [Article creation rules](docs/article-creation-rules.md) before planning, creating, rewriting, or revising
an article or draft. That file contains the repository's editorial rules, both original prompt rule sets,
metadata contract, and saving/verification requirements.

## Available commands

```
  aws-login            Obtain AWS auth token
  clean                Remove build artifacts
  create-local-dynamodb Create local DynamoDB table
  create-local-dynamodb-dummy-fixtures Populate local DynamoDB with dummy data
  delete-cert-infra    Delete cert CF stack
  delete-code-infra    Delete code CF stack
  delete-infra         Delete CF stack
  deploy               Deploy certificates, code bucket, Lambdas, application, and static files
  deploy-cert-infra    Deploy ACM certificate for the domain
  deploy-code-files    Zip and upload Lambda code to S3
  deploy-web-lambda    Build, upload, and deploy only the Web Lambda
  deploy-api-lambda    Build, upload, and deploy only the API Lambda
  deploy-img-lambda    Build, upload, and deploy only the Image Lambda
  deploy-code-infra    Deploy S3 bucket for Lambda / CloudFront code
  deploy-infra         Deploy CF stack for the site
  deploy-site-files    Sync local site files to S3
  down                 Stop local Docker containers
  drop-local-dynamodb  Drop DynamoDB table in local DynamoDB
  fetch-local-dynamodb Fetch 100 records from local DynamoDB
  generate-code-files  Build all Lambda zips
  generate-web-lambda-code-files  Build the Web Lambda zip
  generate-api-lambda-code-files  Build the API Lambda zip
  generate-img-lambda-code-files  Build the Image Lambda zip
  # Individual deploy-* targets also upload the selected artifact and update only that Lambda
  generate-site-files  Run content generator inside Docker container
  get-cert-arn         Show the CloudFront ACM certificate ARN
  get-cert-infra       Show cert CF stack events
  get-code-infra       Show code CF stack events
  get-infra            Show CF stack events
  help                 Show this help
  invalidate           Invalidate CloudFront cache for the site
  login                Open shell in Docker container
  login-scripts        Open shell in scripts Docker container
  logs                 Show logs of Docker container
  open                 Show local site URL
  rebuild              Rebuild and start Docker containers
  recreate-local-dynamodb Recreate DynamoDB table in local DynamoDB & populate dummy data
  restart              Restart local Docker containers
  tail-scripts-logs    Tail scripts logs
  tests                Run the test suite in the isolated test Docker Compose stack
  up                   Start local Docker containers
```

## Local fixtures

Run `make create-local-dynamodb-dummy-fixtures` on an empty local table. Each run prints a random seed.
Use `FIXTURE_SEED=42` to repeat the choices on another fresh table. IDs, receipt codes and timestamps
remain unique. The default creates 96 published articles for homepage pagination. `FIXTURES=minimal` creates 27 and keeps
all 16 categories, 24 topics, drafts, rejected articles and community examples.

The local John Doe account has sample support links, wallets, bookmarks, messages and notifications.
Publishing history is synthetic. No social posts or payments are made. The generator prints links to
standalone pending and completed deletion examples that are unrelated to the demo accounts.

## Sign in with Apple

Sign-in uses Cognito's hosted login page. Apple appears alongside Google when
`APPLE_CREDENTIALS_SECRET_ARN` is set in ignored `.env.prod` and the infrastructure
is deployed. Leave it empty to keep Apple disabled. Both providers use the existing
`/login-callback` and application session cookies; no Lambda credentials are needed.

Follow [AWS's Apple setup guide](https://docs.aws.amazon.com/cognito/latest/developerguide/cognito-user-pools-social-idp-apple.html)
to create an Apple App ID with Sign in with Apple enabled, an associated Services ID,
and a Sign in with Apple private key. Record the Services ID, Team ID, and Key ID.
Configure the Services ID with:

- Domain: `${AWS_STACK}.auth.${AWS_REGION}.amazoncognito.com` (substitute the deployment values).
- Return URL: `https://${AWS_STACK}.auth.${AWS_REGION}.amazoncognito.com/oauth2/idpresponse`.

Create a Secrets Manager secret in the stack's account and region containing JSON
with these fields (use your actual values through the AWS console):

```json
{
  "services_id": "com.example.catalog.login",
  "team_id": "EXAMPLETEAM",
  "key_id": "EXAMPLEKEY",
  "private_key": "<Apple .p8 private key>"
}
```

For `private_key`, remove the `.p8` PEM header/footer and line breaks, leaving the
base64 key body. Set `APPLE_CREDENTIALS_SECRET_ARN` to the secret's ARN. The
CloudFormation deployment identity needs `secretsmanager:GetSecretValue` and,
for a customer-managed encryption key, `kms:Decrypt`. CloudFormation resolves the
secret directly into Cognito; the private key stays out of environment files,
deployment arguments, and Lambda configuration.

On an explicitly authorized infrastructure deployment, Cognito enables Apple with
`email name` scopes and maps email, provider identity, and name. Test first and
repeat sign-ins with both Share My Email and Hide My Email after deployment.
Apple supplies names only on initial consent; a missing name uses the existing
application fallback and no public username until one is chosen. Provider usernames
remain authentication metadata. Hide My Email can create a separate account from Google
because the email addresses differ. Register the application's email sending
domain with Apple's private email relay service to deliver notifications to those
addresses.

For key rotation, create a replacement secret and update its ARN before deploying
the infrastructure. Updating only a secret's value does not cause CloudFormation
to refresh an unchanged Cognito resource. Verify Apple sign-in before revoking
the old key.

## Connecting login methods

Sign in to the profile you want to keep, open **Edit profile → Integrations**, and
select **Connect another login method**. Authenticate with another configured
Cognito sign-in option. Future sign-ins through either identity use the same
profile and articles, even when their email addresses differ.

Sign-in resolves saved provider identities. Matching email addresses do not merge
accounts. Identities already assigned to another application account cannot be
connected; this flow does not merge profiles or move content. Accounts without
email can use the site but cannot receive email notifications.

Release the web and API code together with the infrastructure configuration. The
Cognito client allows `https://api.${DomainName}/auth/login-link/callback`, and the
API receives the existing Cognito domain, user-pool ID, client ID, and client
secret for code exchange. Provider credentials remain in Cognito. Normal sign-in
and login connections verify token signatures, issuer, audience, expiry, and any
access-token hash; connections also verify the nonce. Callback queries are
redacted from request and referrer logs.

## AWS deployment

Use `.env.example` as the template for both environment files. Keep local
development values in `.env`, and configure production deployment values in
`.env.prod`, including the existing public Route 53 hosted zone, domain,
application settings, and AWS profile/region. Both files are ignored by Git.

The single `Makefile` retrieves each value from its intended file without
including or exporting either file wholesale. Local Docker settings, ports, and
the local DynamoDB region come from `.env`. AWS, application, domain, and
deployment settings come from `.env.prod`. Lambda ZIP timestamps are stored in
`.env.prod`, including when a standalone `generate-*-lambda-code-files` command
is used.

To use another production environment file for a command, override its path:

```sh
make PROD_ENV_FILE=.env.staging deploy
```

Authenticate the AWS CLI first (`make aws-login` when needed), then run:

```sh
make deploy
```

The command runs these steps sequentially, including with `make -j`:

1. Deploy `cf-cert.yml` in `us-east-1` and wait for the `static.${DOMAIN_NAME}` CloudFront certificate.
2. Deploy `cf-code.yml` in `AWS_REGION` to create the Lambda artifact bucket.
3. Build all three Lambda ZIPs. Before uploading, verify that the web and API archives each contain
   one root `data.json` matching `shared/data.json` byte for byte. The scoped web and API targets
   enforce the same check. The image Lambda does not use site configuration.
4. Read the CloudFront certificate ARN from its stack output and deploy `cf.yml`
   in `AWS_REGION`, including the API certificate and application resources.
5. Build and upload static files after the application creates the site bucket. The
   website is served directly by API Gateway at `${DOMAIN_NAME}`, while CloudFront
   serves S3 assets from `static.${DOMAIN_NAME}`.

During the first migration from the root-domain CloudFront distribution, the old
`us-east-1` root-domain certificate is retained so CloudFormation can finish the
alias cutover. After the deployment succeeds and CloudFront reports `Deployed`,
that unused certificate can be deleted manually from ACM.

## Lambda layout

The optional `WEB_LAMBDA_MEMORY_MB` setting supplies the CloudFormation parameter
`WebLambdaMemoryMB`. It defaults to 512 MB. Compare 512, 1024 and 1769 MB on an isolated
stack using the same build, data and traffic mix. Measure cold and warm latency, billed duration
and errors on the homepage, directories and article detail pages.

- `shared/` — shared backend code and templates
- `web-lambda/` — website Lambda handler and dependencies
- `api-lambda/` — API Lambda

API endpoints are exposed through the dedicated `api.${DOMAIN_NAME}` API Gateway
custom domain, with no `/api` path prefix.

- `img-lambda/` — S3 image variant Lambda

## TODO

- optimize Projections for DynamoDB indexes
- optimize DynamoDB attributes
- map app's endpoints to api gateway
- delete public images func?
- add users email/sms notifications (post published/liked/disliked, user followed/blocked etc.)
- add meta info for topics and images (created_by, created_at)
- add aria attributes (+allow them in tinymce)
- add footer topic for post/articles, put related articles (Like "Futher reading", based on topics)
- replace env secrets with secrets manager storage (CS becomes slower)
- jpeg images have problems with dimensions determination (on uploads)
- add image watermarks
- add author to the footer
- update logo in google auth
- posts page: add popular topics to "filter by topics" block
- improve post comments
- posts form: submit slugs URL version (instead of queries)
- generate topic combos for post pages (article's topic combos for crawlers)
- remove personal contact details
- add user_name and user_slug attributes to articles, render user in article fragments, sync when user changed
- tinymce: on image change - call api to drop the old image
- content on article edit page is not editable
- cover all the avaiable web/API endpoints with integrations tests
- refactor article voting: vote from 0 to 5 (by star selection), user rating recalculated from article rating
- topics aliases: for example: cache=caching, cdn=content-delivery-network, etc.
- article page: similar articles section shows no the all articles
- article page: auto append/generate "More Articles to Read" paragraph
- add topics_url function
- instead of having article slug uniqueness we should have user_id + article slug uniqueness
- add categories and categories+ pages into sitemap

## Links

- favicon - https://realfavicongenerator.net

## Telegram administrator notifications

The application uses standard Python logging with a console handler and an optional
`TelegramHandler`. Business events use `logger.info(..., extra={...})`; failures
use `logger.error()` or `logger.exception()`. Application code does not call
Telegram directly. The handler attaches once to the `app` logger; child loggers
propagate to it. Third-party library logs are excluded.
This follows Python's [logger/handler model](https://docs.python.org/3/howto/logging.html#advanced-logging-tutorial).

Create a bot with [BotFather](https://t.me/BotFather), start a private chat with
it (or add it to your administrator group), and send it a message. Use the Bot
API's [getUpdates](https://core.telegram.org/bots/api#getupdates) method to find
that message's `chat.id`. Keep the token private; do not commit it.

Set these values in your local `.env`:

```dotenv
TELEGRAM_BOT_TOKEN=your-bot-token
TELEGRAM_CHAT_ID=your-chat-id
TELEGRAM_LOG_LEVEL=INFO
```

`TELEGRAM_LOG_LEVEL` controls Telegram independently of the console threshold:

| Level | Records delivered |
| --- | --- |
| DEBUG | All application logs, including request diagnostics |
| INFO (default) | Activity, other informational logs, warnings and errors |
| WARNING | Warnings, errors and critical failures |
| ERROR | Errors and critical failures |
| CRITICAL | Critical failures only |
| OFF | None |

Missing credentials disable the handler. Invalid levels disable it with a console
diagnostic. This replaces `TELEGRAM_EVENTS_ENABLED` / `TELEGRAM_ERRORS_ENABLED`.
Recreate Docker Compose web/API containers after changing configuration. For AWS,
build/upload both Lambdas and run `make deploy-infra` (or use `make deploy`).
The CloudFormation bot-token parameter uses `NoEcho`.

Activity records cover newly saved users, articles, comments, contact messages,
and article status changes. Resource events include canonical URLs in log context when
a request is available; request-free commands retain identifier context. Existing-user logins do not log registration events.
Web/API exception handlers log unexpected exceptions and HTTP 5xx exceptions at
ERROR, and handled HTTP 4xx exceptions at INFO. Returning a 5xx response directly
does not trigger an exception handler; log the failure where it occurs. Existing logged failures, including publication email failures, also
reach Telegram at the configured level. Handled HTTP 4xx diagnostics use INFO.

The Telegram formatter includes stage, severity, logger name, message, exception
class, and supported record IDs/request context. HTTP errors include the method,
path, client IP, user agent, service and request ID. Query strings, cookies and
authorization headers are excluded. The client IP comes from the ASGI connection
(API Gateway `requestContext.http.sourceIp` in Lambda), not arbitrary forwarded
headers; behind a proxy it may identify the proxy. Full tracebacks remain in server
logs. Event messages exclude content bodies and contact details; keep credentials
and private data out of log messages. The handler redacts its bot token and does
not forward exception text, stack traces or arbitrary extra fields.

Delivery uses [sendMessage](https://core.telegram.org/bots/api#sendmessage), is
best effort, and runs synchronously with a two-second network timeout. It can add
latency per record. There is no background thread, retry queue, or guaranteed
delivery; outages and Telegram rate limits can drop alerts. Delivery errors write
a fixed diagnostic to stderr without re-entering logging or failing the request.
For high-volume durable delivery, use a separate worker/queue or CloudWatch log
subscription rather than an in-process background logging thread.

Image Lambda failures, startup failures and hard timeouts are outside these
web/API application logging hooks.

Run offline logging checks with:
`python3 -m unittest discover -s tests -p test_notifications.py`.
Exception-handler routing checks are in `tests/test_exception_handlers.py` and
run with the normal test suite (they require the application dependencies).

## Public social profiles

Add the site's public accounts to the ordered `contact_socials` array in ignored `shared/data.json`.
Each entry has a Bootstrap icon name without the `bi-` prefix, a display name, and a public HTTPS URL.
Replace the example account before use.

```json
{
  "contact_socials": [
    {"icon": "linkedin", "name": "LinkedIn", "url": "https://www.linkedin.com/company/example/"}
  ]
}
```

Valid `SITE_PINTEREST_PROFILE_URL`, `SITE_TELEGRAM_CHANNEL_URL`, and `SITE_THREADS_PROFILE_URL`
settings replace entries for the corresponding networks. The footer, Contacts page, homepage and article
Follow sections, and article publisher schema use this list. Empty lists hide the link sections.
Publishing connections are separate. Restart the web process after changing settings.
Rebuild the Bootstrap Icons subset if a selected icon is missing.

## Page integrations

Page integrations run only in production and exclude banned sessions. Set the following public
values in the ignored `shared/data.json` packaged with the web Lambda. Leave unused values null.

| Setting | Purpose |
| --- | --- |
| `google_analytics_id` | Optional override of the existing `GOOGLE_ANALYTICS_ID` measurement ID. Omit this key to retain the environment value. |
| `clarity_project_id` | Microsoft Clarity project for masked session recordings and heatmaps. |
| `google_adsense_id` | Publisher ID in the form `ca-pub-` followed by 16 digits. |
| `google_adsense_horizontal_slot_id` | Horizontal display ad unit ID as a string. |
| `startup_fame_url` | Optional link to this site's Startup Fame listing for the homepage badge. |

Eligible pages use the same defaults worldwide. Google Analytics loads once at low priority
and Clarity starts at idle with the body masked. Neither default sends an explicit consent
grant. Provider settings may further restrict collection. Review these defaults against
applicable consent requirements before release.

The bottom-right card and **Cookie preferences** in the footer let visitors control visit
analytics, session recording and advertising independently. The browser stores the configured
analytics choices in `analyticsConsent` and the ad choice in `advertisingConsent`. Changes
apply across tabs. Saved refusals still apply, and a grant for a different set of analytics
services prompts a new choice. Rejecting ads alone leaves analytics unchanged. Global Privacy
Control disables all three services. If storage is unreadable, optional services stay off
until the visitor enables them for that page. The privacy page describes configured providers
without loading their scripts.

| Public page | Analytics | Ad placement |
| --- | --- | --- |
| Homepage | Google Analytics and Clarity | After popular articles and their links |
| Published article | Google Analytics and Clarity | After comments, before recommendations |
| Topic or category | Google Analytics and Clarity | After the article preview |
| Public directories and published listings | Google Analytics and Clarity | After results and pagination |
| Active profile with the published filter | Google Analytics and Clarity | Below the profile grid |
| Creator information | Google Analytics and Clarity | None |
| Contacts | Google Analytics only | None |

Other views omit the integrations. Empty results omit ads. Searches hide the slot when results
disappear, and pagination never adds a second slot. A valid publisher ID alone enables homepage
verification and the seller record at `/ads.txt`. An invalid or absent ID returns 404 there.
Before enabling the slot, set up Google's advertising consent message separately and turn off
Auto ads and Auto optimize. The page requests one horizontal ad only after the visitor
enables advertising and the configured slot approaches the viewport.

## Site branding

Each installation supplies its own artwork. Keep the files in `static/` outside Git
and back them up with the site's private configuration. Before pulling a change that
untracks existing artwork, copy it outside the checkout and restore it afterwards.
For a new site, start with `shared/data.default.json` copied to `shared/data.json`
if the latter is absent. Set the site's name and metadata in that local file.
The defaults render a text-only brand and omit custom icons and cover images.

For example, add these optional fields to the local configuration.

```json
{
  "site_logo_filename": "logo.svg",
  "site_img_filename": "cover_1200x630.png",
  "site_img_title": "Example site cover",
  "site_branding": {
    "version": "v1",
    "light_navbar": true,
    "brand_color": "#23272b",
    "brand_hover_color": "#195b9b",
    "nav_color": "#343a40"
  },
  "show_favicon": true
}
```

Paths are relative to `static/`. Keep the dimensions in the cover filename for link
previews. Enable `show_favicon` when the site supplies `favicon-96x96.png`, `favicon.svg`,
`favicon.ico`, `apple-touch-icon.png`, `site.webmanifest` and the icons it references.
When replacing artwork at the same paths, change `site_branding.version` and update the
manifest icon URLs to match (for example `icon-192.png?_=v2`). Other article images
retain their own URLs. The static build includes ignored artwork, so provide it in
the build checkout before deploying. The worktree setup script copies local static
files. A plain Git clone or archive needs a separate copy.

## Fonts

Configure optional Google Fonts in ignored `shared/data.json`:

```json
"fonts": {"body": "Rethink Sans", "headings": "Rethink Sans"}
```

Each role is optional. Empty settings use Bootstrap's font defaults without Google
Fonts requests. The same family is downloaded once when used for both roles.

## Telegram article sharing

Profile editing has Personal info, Links, Earn, and an owner-only Integrations tab.
An active user can connect one Telegram channel and manually share published
articles to it. Posts contain the title, category, preview, and canonical article
link. Sharing never happens automatically. The connected user and bot must have
posting permission; the application rechecks both before every share. Disconnecting
removes the connection without deleting existing Telegram posts.

Create a shared publisher bot with BotFather and set these in ignored `.env.prod`:

```dotenv
TELEGRAM_PUBLISHER_BOT_TOKEN=
TELEGRAM_PUBLISHER_WEBHOOK_SECRET=
```

Use a separate bot from Telegram logging, and generate a random webhook secret of
32–256 letters, digits, underscores, or hyphens. Deploy the infrastructure and API
changes together through the normal deployment workflow. Publisher credentials
are passed only to the API Lambda; users never enter their own bot tokens.

Review webhook registration using the deployed API base URL:

```sh
docker compose -f docker-compose.scripts.production.yml run --rm \
  -e API_BASE_URL=https://api.example.com scripts-production \
  python scripts/configure_telegram_webhook.py
```

Add `--apply` to register the reviewed webhook. Review output redacts the secret.
Registration does not send messages or drop pending updates. Until the bot token
and secret are configured, the profile explains that connections are unavailable.
Connection links expire after ten minutes and are bound to the initiating account
and the Telegram user who starts the connection. Webhook requests require the
configured Telegram secret header. Temporary records are removed on completion,
replacement, or disconnect; expired links cannot complete a connection.

### Account email notifications

The profile editor's Notifications tab controls website alerts and offline emails. Private messages, manual
article status changes, articles matching subscribed interests and comments on your articles are on by default.
Profile follows and blocks, article likes and dislikes, shares and share clicks, and anonymous bookmarks are
off by default. Each saved choice overrides its default independently.
Toggling or switching an existing reaction does not send another email.
Emails are sent after successful writes, and delivery failures do not undo the action. Production uses SES and
`SES_FROM_EMAIL`; development saves multipart text/HTML messages in `EMAIL_FILES_DIR`.

Both API Gateway stages have access logs with 14-day retention. These infrastructure changes take effect on the
next explicitly requested deployment.

## Sharing, support links, and image branding

Article owners have Telegram and Threads controls on their own article pages. Connect accounts in
**Edit profile → Integrations**. Sharing is manual and requires a published article and an active account.
Confirmed shares save a timestamp independently of article edits; “Share again” is an intentional new post.
A timeout or uncertain provider response keeps the button disabled and asks the owner to check the destination.
Share-history storage failures never turn a successful remote post into a failed share.

Telegram posts attach the article's cover image when present, with the escaped title, category, preview,
and canonical URL in a caption. Text-only posts retain link previews. Only the preview is shortened to fit
Telegram's text/caption limit. Full article content is never sent. Threads uses the same metadata and optional
cover image; image processing continues while the page stays open. An uncertain publish is checked once
against recent posts and is never automatically repeated.

Configure `THREADS_APP_ID`, `THREADS_APP_SECRET`, and `THREADS_TOKEN_ENCRYPTION_KEY` in ignored `.env.prod`.
Generate the encryption key with `python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`.
Configure the app's OAuth redirect as `https://api.YOUR_DOMAIN/integrations/threads/callback` and grant
`threads_basic` and `threads_content_publish` access. The API encrypts tokens and binds them to the account,
Threads identity, and app ID. Changing the encryption key requires reconnection. Tokens and authorization
codes are excluded from callback access logs. These credentials are separate from any import provider.
Rebuild the API and test images after adding the API-only `cryptography` dependency.

The **Earn** profile tab preserves Buy Me a Coffee and supports up to 20 additional named HTTPS support
or membership links. Links can default to all articles or selected categories and can be hidden from the public profile independently.
Article forms can inherit these defaults or choose an explicit subset. Existing links default to all articles. Profile editing shows
reader click totals; owners also see article-specific totals beside their article's support links. Counts
exclude owner clicks and are best effort, not unique-visitor analytics. POST navigation uses HTTP 303 redirects, rejects cross-origin
submissions and prefetches, and works without JavaScript; signed internal API notifications keep database mutations in the API Lambda.
Existing Buy Me a Coffee links retain their current behavior and are not included in the new counters.

Optional article watermarks are disabled by default. Enable them in ignored `shared/data.json`:

```json
"article_media_watermark_enabled": true,
"article_media_watermark": {
  "text": "example.com",
  "position": "bottom-right",
  "opacity": 0.5,
  "relative_font_size": 0.025,
  "padding": 0.025,
  "center": false
}
```

Omit `text` to use the website hostname. Only newly uploaded article-editor images are branded; existing
images, avatar/category uploads, and animated images keep their current behavior. Static JPEG, PNG, WebP,
and AVIF originals are saved before publishing resized branded copies. Production stores originals in a
separate encrypted, private, retained S3 bucket. Locally they live in ignored `.media-originals/`, mounted
outside the public static directory. Never configure `MEDIA_ORIGINALS_DIR` inside `STATIC_FILES_DIR`.

## Background sitemap generation

`POST /generate-sitemap` returns HTTP 202 with `status: accepted` and the sitemap URL. A dedicated
15-minute Lambda uses the API bundle to generate and submit the sitemap, reloading the actor and checking
current permission before writing. It processes one invocation at a time and logs completion or failure.
The local API runs this work in a single background thread. Production requires `SITEMAP_FUNCTION_NAME`,
provided by CloudFormation; asynchronous function-error retries are disabled.

If Utils cannot confirm that a request reached the worker, check the current sitemap and worker logs
before submitting another request. The link can still show the previous generation. CloudFront caches
the sitemap index and numbered parts for at most five minutes and requires browsers to revalidate them.
Generation still requests invalidation only for the exact files it wrote. Other assets keep their existing cache policy.

Infrastructure and API/static changes must be deployed together when deployment is explicitly requested.
The sitemap worker shares `ApiFuncS3Key`, so subsequent API bundle updates also require an infrastructure
update to refresh the worker. No credentials, webhook registrations, deployment, or live posts are created
by implementing or testing these features.

## Feedback and community activity

Article sidebars include an attribution-report link that opens Contacts with the canonical article URL
and fields for the original creator and source. The navigation and Contacts page offer an improvement
suggestion with a structured message. Prefills are escaped and limited to the form's 1000-character limit;
they do not submit or send anything automatically.

Telegram posts include a subscribe link when the connected channel has a public username. Threads posts
include a link to follow the connected account. Truncation reserves the title, article URL, and footer,
shortening only the preview. Private Telegram channels do not expose an invite link.

Profiles have separate notification preferences for new article comments and article shares.
Emails follow successful persistence, skip self-notifications
and inactive recipients, and never undo an action if delivery fails. Comment emails link to the comment's
rendered anchor.

The application tracks given and received totals for article reactions, comments, blocks,
and sharing by channel. Share controls support WhatsApp, Telegram, X, Bluesky, Threads, Facebook,
LinkedIn, Reddit, and email using the canonical page URL. Clicks count opening a sharing control; they
do not establish that a post was sent. Confirmed Telegram/Threads posts are counted separately.
Server-issued publishing IDs and client event UUIDs prevent retries from counting the same event twice. Uncertain remote publishing results remain uncounted, and analytics failures never turn a
successful remote post into a failed share. Reaction transactions check the previous saved action and
return 409 when it changed concurrently rather than applying a stale counter transition.

Directional reaction/comment counters need a historical backfill for complete totals. The maintenance
command scans durable relations and comments separately for each selected user. It defaults to read-only,
reports all intended counters, and guards writes against concurrent activity. It does not replay reactions,
send emails, or reconstruct historic share counts from publication timestamps.

```sh
docker compose -f docker-compose.scripts.production.yml run --rm scripts-production \
  python scripts/rebuild_engagement_statistics.py --table-name YOUR_TABLE --user-id USER_ID
```

Review dry-run output before adding `--apply`. Repeat `--user-id` for multiple accounts, or configure
`DYNAMODB_TABLE` instead of supplying `--table-name`. Successful reruns skip unchanged counter sets;
item errors remain retryable and cause a nonzero exit. A concurrent change leaves that user's counters
untouched; rerun it after activity settles. Authentication, permission, and configuration failures stop
execution. No new DynamoDB index is required.

Structured action context appears in console/CloudWatch logs as well as Telegram.
Sign-in and sign-out events include the profile URL; contact submissions include
the message ID and, for signed-in senders, their profile URL.

### Facebook Page publishing

Authorized administrators can connect a site-wide Facebook Page in **Utils** and share published
articles they own from the article’s sharing panel. See the
[Facebook Page setup and publishing guide](docs/facebook-page-integration.md).

### Social accounts and scheduling

See [personal and project social accounts](docs/project-social-integrations.md) for provider registration,
TikTok Inbox and Direct Post, per-account schedules, and local worker dispatch.

### LinkedIn publishing

Owners can connect a LinkedIn profile or Company Page under **Edit profile → Integrations**, then
select **Post preview to LinkedIn** on a published article. This creates a public feed post with
the title, category, public preview, and a clickable link back to the original SysDesPro article.
It does not create a native long-form LinkedIn article or export the full article body. Article
link cards contain the supplied title and preview; no thumbnail is uploaded.

In the LinkedIn Developer Portal, enable **Share on LinkedIn** and **Sign In with LinkedIn using
OpenID Connect** for the app. Register the personal callback and, for project publishing, the project callback on the same app.

```text
https://api.YOUR_DOMAIN/integrations/linkedin/callback
https://api.YOUR_DOMAIN/integrations/project/linkedin/callback
```

Set these API-only settings (also in ignored `.env.prod` for deployment):

```dotenv
LINKEDIN_APP_ID=YOUR_CLIENT_ID
LINKEDIN_APP_SECRET=YOUR_CLIENT_SECRET
LINKEDIN_TOKEN_ENCRYPTION_KEY=YOUR_FERNET_KEY
LINKEDIN_API_VERSION=202610
```

Generate the encryption key with `cryptography.fernet.Fernet.generate_key()`. Keep it stable;
changing it or the app ID requires reconnection. `API_BASE_URL` and `WEB_BASE_URL` must be HTTPS.
The version defaults to `202610`; update it as LinkedIn retires API versions. Web rendering does
not need access to LinkedIn credentials. API, web, and infrastructure changes must ship together.

Company Page publishing defaults to off. Once the app has Community Management access with
`rw_organization_admin` and `w_organization_social`, set `linkedin_page_publisher_enabled` to
`true` in the ignored `shared/data.json`. In Edit profile or Utils select **Company Page**,
authorize as a Page administrator, then choose the Page and click **Use this Page** within
ten minutes. The previous connection stays active until confirmation. A project destination
allows authorized managers to publish as the selected member or Page.

For personal profiles the app requests `openid profile w_member_social`; users authorize through LinkedIn and never
enter tokens. This connection does not add a SysDesPro sign-in method or merge accounts. Tokens
are encrypted and bound to both accounts and the app. Pending consent is short-lived, bound to
the browser and authenticated session, and claimed once before exchanging the authorization code.
Expired or revoked access requires reconnection; partner-restricted refresh-token access is not
assumed. Disconnecting removes local credentials and leaves existing posts in place.

Confirmed posts record `linkedin_shared_at` and `linkedin_publish` engagement counts without
changing article timestamps. A timeout or incomplete provider response remains unconfirmed;
the browser disables retries until the owner checks LinkedIn. Local history failures preserve
confirmed remote success. No new dependencies or DynamoDB indexes are required.

Provider references: [OAuth2](https://learn.microsoft.com/en-us/linkedin/shared/authentication/authorization-code-flow),
[OpenID Connect profile](https://learn.microsoft.com/en-us/linkedin/consumer/integrations/self-serve/sign-in-with-linkedin-v2),
and [Posts API](https://learn.microsoft.com/en-us/linkedin/marketing/community-management/shares/posts-api).

### Background services and indexed topic listings

Profile identity propagation, replay-safe support click counting, and resumable
account erasure run in the API-owned background worker. See
[background work and account deletion](docs/background-work.md) for behavior,
provider callback configuration, and deployment requirements.

Published popular-topic pages read the ordered DynamoDB index directly.
For an existing or restored table, complete the [guarded backfill and verification](docs/topic-listing-performance.md)
before serving traffic.

### Independent development worktrees

Run `python3 scripts/create_worktree.py FEATURE_NAME` from the main checkout.
It creates a sibling checkout from committed HEAD, assigns separate Docker
projects and available development/test ports, copies local configuration and
ignored media, initializes its local database, and runs the tests. Use
`--prepare-only` to configure without starting services and `--resume` to
continue interrupted setup. Uncommitted application changes stay in the source
checkout. Use separate browser profiles because localhost cookies are shared
across ports.

Each worktree uses ignored `.env.test.local`; its settings take precedence over
the tracked legacy `.env.test`. For your own local test settings, copy
`.env.test.example` to `.env.test.local` and adjust ports. Production `.env.prod`
is a link to the main checkout's file. Production build/deployment commands
acquire a shared lock before rereading settings, preventing timestamp races.
The invoking checkout still supplies its code; sharing configuration does not
authorize deployment. `PROD_ENV_FILE` can select another environment explicitly.

### Publishing controls

Article owners see one compact publishing panel for configured Telegram,
Threads, and LinkedIn providers. Buttons show connection and prior-share state.
Unconfigured providers are omitted from article pages and creator promotions.
The web Lambda receives only capability flags; publisher credentials remain
API-owned. Profile connections still use the API's `configured` status.
Topic listing filters submit on change. Profile activity uses scrollable HTML
cells with accessible dates and counts instead of a scaled SVG.

## Search indexing

Page metadata and the sitemap worker use the same eligibility functions in `shared`.
Published articles qualify individually. An archive, category or topic detail, or active author
profile needs at least three published articles. Both archive sort orders qualify. Only nonempty,
default directories qualify, excluding prefix searches and pagination. A display limit below three
triggers a bounded sample of the matching archive without changing the visible page or cursor.

The sitemap counts archive inventory during its existing published article pass. Detail pages and
profiles use the same stored counts as the web renderer. Deploy both Lambdas and refresh the sitemap
worker before regenerating the sitemap.

## Homepage site statistics

The homepage and unfiltered public article listings each read one strongly consistent DynamoDB item
with `pk=SITE` and `sk=STATISTICS`. Their search titles use the published article count when it exceeds 15.
It counts published articles, all categories, indexed topics (including those with no remaining
articles), and active members in the directory. Until initialized, the homepage derives article
and category totals from categories and shows preview counts with a plus sign for truncated lists.

Deploy the web, API and background writers together and let old invocations finish. Preview the totals
before initializing the item or repairing drift.

```sh
docker compose -f docker-compose.scripts.production.yml run --rm scripts-production python scripts/backfill_site_statistics.py --production
```

After review, repeat with `--apply` and run the preview again to verify `changed` is false.
If a concurrent counter change fails the revision check, start with a fresh preview.
For local data use `docker compose exec -T scripts python scripts/backfill_site_statistics.py`.
New dummy fixtures initialize the item before inserting data.

## Homepage discussion rollout

The homepage reads up to three cards from the existing `POST_COMMENTS_BY_CREATED_AT` index in one query.
The API copies the article link, title and commenter details onto each comment. Only public comments carry
the feed key. Worker propagation and DynamoDB index updates are eventually consistent. The article endpoint
still checks access against the current article.

Deploy the background worker and API writers first. Let old writers finish, then preview the historical repair.

```sh
docker compose -f docker-compose.scripts.production.yml run --rm scripts-production python scripts/backfill_comment_snapshots.py --production
```

Use `--article-id ID` to inspect one article. The default preview scans the base table, including hidden comments.
After explicit approval, repeat with `--apply`. Rerun the preview until it reports zero changes before deploying
the web reader. Legacy comments without owner data are skipped by that reader. The repair preserves comment
text, timestamps and counters. It is safe to preview again after an interruption or concurrent edit.

Use the same command with `--resume-sync` to list unfinished discussion updates. Adding `--apply` after approval
resumes those updates from their saved cursors.

For article card labels, use the same command with `scripts/backfill_category_snapshots.py` instead.
It visits the category index for each publication state. Limit it with `--category SLUG` or inspect unfinished
renames with `--resume-sync`. Preview first and verify zero remaining changes after an authorized apply.

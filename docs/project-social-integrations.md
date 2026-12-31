# Personal and project social accounts

Active operators with both `utils` and `manage-project-social` can connect or replace the project's Telegram, Threads, Pinterest, LinkedIn, Instagram, TikTok, X and YouTube accounts in **Utils**. The existing Facebook Page card keeps its `manage-facebook-page` permission. Root includes both permissions. **Social accounts** remains visible to authorized operators when no provider is configured. Public site follow links and personal connections have their own settings and records.

Authors connect personal destinations under **Edit profile → Integrations**. Only owners can use their connections for their own published articles.

An authorized operator can share any published article from its **Publish to project accounts** panel. Article owners also see their personal publishing options. Project and personal posts have independent receipts, share history, and counts. The provider receives the article title, public preview, canonical link, and, where supported, its cover. Instagram and Pinterest need a public cover. LinkedIn creates a link post as the connected member or Company Page.

## Provider setup

| Destination | Application setup |
| --- | --- |
| Facebook Page | Use the Facebook Page app and choose a Page with publishing access. Personal and project selections are independent. |
| TikTok | Configure `TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET`, and a persistent Fernet `TIKTOK_TOKEN_ENCRYPTION_KEY`. Verify the static domain and use a JPEG or WebP article cover. |
| Telegram | Use the existing publisher bot and webhook. Connect in Utils and use the bot's channel picker. The connecting Telegram account and the bot need posting access. |
| Threads | Use the existing Threads OAuth app with `threads_basic` and `threads_content_publish`. |
| Pinterest | Use the existing Pinterest app and publishing scopes. Pick a public board owned by the connected account in Utils. |
| LinkedIn | Use the same publishing app as personal connections. Choose a member profile or enable Company Pages with `linkedin_page_publisher_enabled` and administrator access. See [LinkedIn setup](../README.md#linkedin-publishing). |
| Instagram | Configure `INSTAGRAM_APP_ID`, `INSTAGRAM_CONFIG_ID`, `INSTAGRAM_APP_SECRET`, and `INSTAGRAM_TOKEN_ENCRYPTION_KEY`. Use Facebook Login for Business and select one Professional Instagram account with content publishing access. |
| X | Configure `X_CLIENT_ID`, `X_CLIENT_SECRET`, and `X_TOKEN_ENCRYPTION_KEY`. Enable OAuth 2.0 with `tweet.read tweet.write users.read media offline.access`. X also accepts [the legacy alias `media.write`](https://docs.x.com/fundamentals/authentication/oauth-2-0/authorization-code). |

Register the exact callback `/integrations/project/<provider>/callback` on the HTTPS API origin for each project OAuth provider except Facebook. Both Facebook modes use `/integrations/facebook-page/callback`. Personal Instagram, TikTok and X use the corresponding project callback with account-bound state. Use the lowercase provider name from its Utils card ID, such as `x` or `instagram`. Existing personal callback URLs continue to serve personal connections. Both application origins need HTTPS. For local OAuth development, use HTTPS origins configured in both Lambdas.

The Instagram, TikTok and X app secrets and persistent Fernet keys belong in production SecureString parameters. App and configuration IDs are String parameters. Deployment injects credentials into the API Lambda, supplies the background worker with credentials for scheduled providers and sends capability flags to the web Lambda. Deploy the API, web, and CloudFormation changes together after authorization.

Instagram can use a public JPEG cover. App-hosted covers are sized for Instagram and staged as JPEGs in the private originals bucket under `project-publishing/`. The presigned URL is valid for an hour and the bucket lifecycle removes the temporary object. X uploads app-hosted covers and can publish a link post when the cover uses an external URL.

## YouTube channel access

Enable YouTube Data API v3 in Google Cloud. With the website's existing Web application OAuth client,
add `https://api.YOUR_DOMAIN/integrations/project/youtube/callback` alongside the Cognito redirect URI.
Keep sign-in scopes unchanged. When rotating the shared client, update both sets of parameters together.
Store `YOUTUBE_CLIENT_ID` and the optional `YOUTUBE_CHANNEL_ID` as String parameters. Store
`YOUTUBE_CLIENT_SECRET` and a stable Fernet `YOUTUBE_TOKEN_ENCRYPTION_KEY` as SecureString parameters.
These YouTube settings belong to the API and background Lambdas. Use the channel's permanent ID starting with `UC` to
prevent an operator from connecting a different channel, even one with the same display name.

In **Utils → Social accounts → YouTube**, choose **Connect**, sign in as an owner and select the
project channel in Google's account chooser. Confirm the displayed channel link after returning to Utils.
Reconnect older grants to allow `youtube.readonly` and `youtube.upload` with offline access.
The API checks the signed-in channel with `channels.list(mine=true)` and stores the grant encrypted.
Disconnect removes the project's saved authorization. Google also lets the owner revoke app access in
their account settings. Existing videos remain on YouTube.

Choose **Upload a video**, select a prepared MP4 up to 512 MiB, review the title, description,
visibility (private by default) and audience, then select **Upload to YouTube**. Keep the page open until
the transfer to private storage finishes and the upload is queued. The worker checks the operator and
channel, streams the same staged file in 8 MiB chunks and records the resulting video link. The originals
bucket accepts signed form posts from the site origin. Staged files expire under its one-day lifecycle rule.
Reload Utils to recover the latest upload status within 24 hours. If the result is uncertain, check
YouTube Studio before starting another upload. YouTube uploads are independent of scheduled article shares.

## Publish behavior

Each explicit share uses a UUID. The API claims each publishing step before calling the provider and rechecks the published article, owner, and project connection. It performs later steps only for an active receipt. A timeout or incomplete confirmation requires checking the destination before starting a new share. An accepted remote post remains successful even if saving local history fails.

A connecting operator's account erasure removes the associated project connection. A replacement recorded by another operator remains valid. Disconnecting or erasing the local connection leaves previous provider posts in place.

## TikTok review

Inbox delivery uses `user.info.basic` and `video.upload`. The creator completes the post in TikTok. Inbox delivery is recorded separately from confirmed publication. For approved Direct Post use, set `tiktok_direct_post` to true in the shared site configuration and reconnect with `video.publish`. Review the creator account, preview, privacy, comments, disclosures and consent for each post. Keep this mode disabled for tools limited to operator-managed accounts. Follow the [TikTok developer guidelines](https://developers.tiktok.com/docs/en/content-sharing-guidelines).

## Scheduled project publishing

In Utils, enable scheduling for each connected destination and choose an interval from 1 to 168 hours. Scheduling starts disabled with a three-hour interval. TikTok and personal accounts use manual sharing only.

On a published article, choose **Schedule** under **Publish to project accounts**. Review the time and the suggested caption for that destination. Edit the plain text to include a takeaway or a specific question, then choose **Confirm schedule**. The publisher adds the canonical article link. Telegram also keeps the category, title and channel footer. Pinterest keeps the Pin title. The counter accounts for the destination’s text allowance. If the title, preview or caption contains an earlier year or time-sensitive wording, check that the post will still be accurate on its publication date and confirm the warning.

For an upcoming reservation, choose **Edit caption** and then **Save caption**. This preserves the article, destination, publication time, queue position and trigger. Older reservations without a saved caption show a suggestion that takes effect only when saved. If someone else changes the caption or schedule during review, reopen it before saving. Only upcoming posts that have not started publishing can be edited. For posts booked directly on a social network, use that network’s scheduler.

Use the article controls to cancel a reservation or retry a failed schedule setup. Check the remote account before dismissing an unconfirmed outcome.

Scheduled Pins stay bound to the board selected at booking. If the board changes or the job has no recorded board, the article shows **Reschedule**. Check the board in Utils, cancel the old schedule and book again. If the job shows **Needs review**, check Pinterest for an existing Pin before dismissing it.

Production uses one-time EventBridge Scheduler triggers targeting the API background worker. Deploy the infrastructure, worker, API, web and static changes together after authorization. The worker rechecks the operator, connection and article before posting. Changing the destination requires a new reservation.

Local bookings stay in DynamoDB. Inspect jobs with `docker compose exec -T api-lambda python - threads < scripts/run_scheduled_publish.py`. Substitute the provider key as needed. To dispatch one due job after authorization, add its quoted job ID and `--apply` after the provider. This can publish to a real account.

## Reviewed social lessons

Prepare an [offline media pack](social-creatives.md) and inspect each image, quiz and PDF against the published article.
One Facebook or Threads slot uses one diagram. Instagram uses six ordered JPEGs in one carousel. Telegram sends one
anonymous quiz, with a short explanation, answer diagram and guide link inside the quiz. The original article cover
and personal publishing behavior stay unchanged. **Edit caption** shows the approved media and preserves it on save.
Review the quiz answer and any date warning before saving. Standard slots keep the normal article treatment.

Use the [pilot schedule and measurement guide](social-metrics.md) to select the arm and assign one random public
campaign code per post. LinkedIn documents and X images are scheduled directly on the verified project accounts.
Attach the four-page PDF or the diagram with alt text in that account's composer. Include the tagged canonical link
in the caption. Check the saved attachment, link, time and identity in the native schedule.

For an app-managed queue, first check eligibility, share history, the account and the exact slot. Prepare a JSON
array of assignments in an ignored directory. Each row uses the provider, article ID, canonical URL, scheduled UTC
milliseconds, campaign and the job ID and caption version from the scheduler preview. A new reservation requires
an explicit null job ID and the previewed next slot. Preview and apply new slots in order, one at a time.

```json
[{"provider":"threads","article_id":"sample","url":"https://example.org/@author/cache-expiry","scheduled_at":1800000000000,"campaign":"threads-diagram-012345abcdef","job_id":"PENDING#example","caption_version":"example"}]
```

Use the maintenance image built from the current `scripts/requirements.txt`. Verify the active API and worker
support the selected formats before applying. For standard posts the manifest entry only needs the title, URL
and reviewed captions. Use `provider-standard-<12 random lowercase hex digits>` for its campaign.

```sh
docker compose -f docker-compose.scripts.production.yml run --rm --no-deps -T scripts-production \
  python scripts/assign_social_creatives.py .tmp/lesson-build/manifest.json .tmp/assignments.json --user-id USER_ID
```

Inspect each dry-run record. Check time-sensitive text before adding `"date_reviewed": true` where needed and
repeat the preview. Copy the matching output's `review_sha256` into each reviewed assignment. The digest binds the
operator, slot, article, version, caption, campaign and media. After authorization repeat the command with
`--apply`. The script creates missing JPEGs under content-addressed keys in the site bucket, verifies the public
bytes and calls the application scheduler. It skips identical assignments. Check the saved article pointers and
enabled triggers. A changed job or failed public image check needs a fresh review. Never cancel a live booking
to swap its attachments.

# Measuring social posts

Run `python3 scripts/social_metrics.py --plan` to print the proposed slots. This command is offline and never books posts. The pilot runs January 14 through February 10, 2027 in America/Chicago. Each of the six article networks keeps its existing times. January 14 starts with P1 in the morning and standard in the evening. The pairing reverses each day, giving each format 14 mornings and 14 evenings per network. Outside those 28 days `pilot_arm(scheduled_at)` returns `None`. Keep topics comparable and use different eligible articles for every slot on a network. YouTube, Pinterest and TikTok are outside this pilot.

## Collect observations

The scheduler writes a measurement record only for a confirmed project publication with a reviewed campaign. The record and the completed reservation change in the same transaction. An unconfirmed delivery stays outside the report. For native LinkedIn and X posts, verify the Page or account, article, permanent post ID and actual publication time before adding a line to the ignored `.tmp/social-metrics/native.jsonl`. Do not include scheduled drafts or welcome posts. Keep provider IDs as strings. For LinkedIn use the same activity, share or ugcPost URN consistently. All timestamps are UTC Unix milliseconds.

The following examples are synthetic.

```json
{"status":"published","provider":"x","post_id":"12345","article_id":"example","format":"diagram","campaign_content":"x-diagram-012345abcdef","scheduled_at":1799934960000,"shared_at":1799934965000}
```

Take one snapshot per post from 72 hours after confirmed publication until just before hour 73. Check around 8:35 AM and PM Chicago time, then check delayed posts at their individual `due_at`. When a provider offers an exact historical 72-hour window, use its actual cutoff as `observed_at`. Never backdate a later lifetime count. Save reviewed aggregate exports in `.tmp/social-metrics/counts.jsonl` and retain the files across runs. Omit anything the provider cannot measure. Zero is a measured count.

```json
{"provider":"x","post_id":"12345","campaign_content":"x-diagram-012345abcdef","observed_at":1800195300000,"metrics":{"views":118,"replies":3,"meaningful_replies":1,"shares":0}}
```

Record the provider's exact metric. Use `views`, `impressions`, `reactions`, `replies`,
`meaningful_replies`, `shares`, `saves`, `reposts`, `forwards`, `bookmarks`, `followers_gained`,
`quiz_voters`, `quiz_correct` and `article_visits`. Keep shares separate from reposts and views
separate from impressions. Count an engineering question, rationale or concrete example once
per substantive reply throughout the pilot. Only use followers attributed by the network to a
specific post. For Telegram, record the anonymous voter total and the correct option's count
from the same confirmed quiz. Keep voter identities, reply text, raw provider exports and
credentials out of the files. Reviewed exports require no paid X API access.

For account-level reporting, optionally supply `--channels .tmp/social-metrics/channels.jsonl`
with one line per network for the completed Chicago date range selected by `--since` and
`--until`. Record profile visits, both follower totals at the range boundaries, or both kinds
of data. Net follower growth is the ending count minus the starting count. The report keeps
these observations separate from posts and pilot arms. For Instagram, keep shared profile
link activity at this level.

```json
{"provider":"instagram","since":"2027-01-14","until":"2027-02-11","followers_start":120,"followers_end":124,"profile_visits":52}
```

Run production reports through the maintenance service. Omit any optional files that have no rows yet. This example covers all upgraded bookings through January 13 and the pilot. Dates select actual publication time in Chicago with an inclusive start and exclusive end. Omit both dates for the pilot alone.

```sh
docker compose -f docker-compose.scripts.production.yml run --rm --no-deps -T scripts-production \
  python scripts/social_metrics.py --production --since 2026-12-31 --until 2027-02-11 \
  --posts .tmp/social-metrics/native.jsonl --metrics .tmp/social-metrics/counts.jsonl \
  --collect facebook-page --collect instagram
```

Without `--collect` the report reads the scheduler records, supplied exports and saved observations only. With `--collect` it requests aggregate counts for eligible, unmeasured posts using the current project credentials and the existing [Facebook Page post](https://developers.facebook.com/docs/graph-api/reference/page-post/) and [Instagram media](https://developers.facebook.com/documentation/instagram-platform/reference/instagram-media) transports. Install the API's cryptography dependency in the maintenance image before using those transports. No token renewal, sharing, connection changes or database writes occur. After reviewing the dry run, repeat with `--apply` to retain the first successful observation under `.tmp/social-metrics/observations/`. This local directory must persist between runs. If access or rate limits block collection, stop and use reviewed counts for that network. Omit its collector on the next run.

The Instagram connection uses Unified Login. The collector verifies the media ID and owner,
then reads likes and comments. Meta restricts the [media fields for saves and shares](https://developers.facebook.com/documentation/instagram-platform/reference/instagram-media#fields)
to Facebook Login. For missing counts, check native Insights on the verified parent post in
the collection window. Copy only visible aggregate values into the reviewed counts file with
the same post ID and campaign code. For example, use the carousel's saves, shares and views,
leaving hidden fields absent. Never sum child slides or guess from account reach. If an export
cannot verify the period or the post, leave those counts unavailable.

## Verify article visits

Each pilot article link carries a single public `sdp` code, for example `?sdp=x-diagram-012345abcdef`. Use the network, actual format and a unique random 12-digit lowercase hexadecimal suffix per booking. Do not derive the suffix from an account, author or visitor. Untagged native links use `campaign_content: null` and cannot receive attributed visits. The web template sends only a validated code on public articles when visit analytics are active. The page location and referrer remain query-free.

1. Inspect the final link on each network, including redirects. Check the destination article and its exact code. For an authorized visit, verify the [GA4 configuration fields](https://developers.google.com/analytics/devguides/collection/ga4/reference/config) for campaign source, medium, name and content. Confirm that declining analytics or enabling Global Privacy Control prevents loading analytics.
2. Check the [GA4 session dimensions](https://developers.google.com/analytics/devguides/reporting/data/v1/api-schema) for manual source, medium, campaign and manual ad content against the receipt and landing article. Count attributed sessions for the first 72 hours only. Exclude tests and leave visits unavailable when the time window, link or campaign cannot be verified. A shared profile link alone cannot establish an individual article source.
3. Append the matching aggregate row to the reviewed counts. The join requires the same provider, post ID and campaign code. Multiple rows may supply different metrics. Conflicting counts are rejected.

```json
{"provider":"x","post_id":"12345","campaign_content":"x-diagram-012345abcdef","observed_at":1800194165000,"ga4":{"source":"x","medium":"social","campaign":"design_pilot"},"metrics":{"article_visits":4}}
```

## Interpret the report

| Network | Main rate per 1,000 | Additional measurements |
| --- | --- | --- |
| Facebook | Shares per 1,000 views | Substantive comments |
| Instagram | Saves per 1,000 views | Shares |
| Threads | Substantive replies per 1,000 views | Reposts |
| Telegram | Forwards per 1,000 views | Quiz voters per 1,000 views and fraction correct |
| LinkedIn | Reposts per 1,000 impressions | Substantive comments |
| X | Reposts per 1,000 impressions | Substantive replies and bookmarks |

Each `rates` entry includes the number of paired publications (`n`), the summed numerator
and denominator, and the resulting value. Divide the summed counts by the summed exposures
for those same posts and multiply by 1,000. For `quiz_correct_fraction`, divide correct
votes by voters without scaling. A measured zero numerator counts. A missing value or zero
denominator excludes that post from that rate. If there are no usable pairs, the rate is null.
Inspect each rate's `n` against `published` and the `coverage` breakdown before comparing arms.
An observed post can still lack the metrics needed for a particular rate.

Each line pairs one confirmed publication with its due time, observed values and pilot assignment. The final summary compares the mean per observed post and sample count for each metric within each network. Missing data stays null. Review deviations and outstanding observations before drawing conclusions. The format breakdown covers the full selected window. The pilot comparison includes only posts whose delivered format matches the original slot assignment and excludes pre-pilot upgrades. If publication was delayed across a date boundary, widen the reporting window to include it. Preserve the measured coverage when reporting sparse results.

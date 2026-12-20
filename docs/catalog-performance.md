# Catalog performance and rollout

## Release dependencies

- Ship the versioned files under `static/vendor` and the optional scripts with the web templates. The Bootstrap Icons CSS and preload fragment must reference the same font fingerprint. Regenerate them using the instructions in `scripts/build_bootstrap_icons.py`.
- Coordinate the web and API Lambdas for shared listing fragments and the article creation redirect. Refresh the sitemap worker from the API artifact as part of the infrastructure update.
- Ship the image worker with the EventBridge WebP rule. Generated variants trigger a metadata check and stop there. Animated uploads and originals are preserved. Existing WebP files have no automatic backfill. Browsers fall back to the original when a requested variant is missing. Monitor missing variant requests and image worker invocation volume.
- The CloudFront changes enable HTTP/2 and HTTP/3 and compression on static assets. Check freshly versioned URLs when measuring static compression. Guest HTML compression varies on Cookie and Accept-Encoding. Signed-in pages bypass it.

## Measurement

Compare the baseline and candidate on the same data, region and viewport. Record compressed HTML bytes, response time, browser request count, largest contentful paint and cumulative layout shift on the homepage and a populated archive. Separate cold and warm loads and check the 576px and 992px grid transitions.

Compare web Lambda durations and billed GB-seconds at 512 MB and 1,769 MB before changing memory. Track DynamoDB calls and payload sizes separately from consumed capacity. Card projections reduce returned data without changing the size of the underlying items read.

The homepage already sums published counts from the category records it loads. A separate global counter would duplicate writes. Avoid IP-based blocking until the trusted client address can be distinguished from the CloudFront hop and client-supplied forwarding headers.

## Maintenance

- Run `python scripts/audit_article_catalog.py --limit 100` in the scripts service for a read-only sample. Omit the limit for a full comparison with category totals. Production uses `scripts-production`. Recheck discrepancies after concurrent publishing and index propagation before considering repairs.
- `make create-local-dynamodb-dummy-fixtures FIXTURES=minimal` populates a smaller local catalog. The default target retains full fixtures.

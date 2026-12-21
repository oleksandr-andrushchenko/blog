# Ordered topic listings and rollout

Published topic relations retain their existing `POST_TAG_COMBO#...` / `POST#...`
keys and gain compact category, creation-time, and rating metadata. The sparse
`TAG_COMBOS_BY_RATING` GSI orders each topic combination by rating and article ID,
including negative ratings and deterministic ties.

Normal popular-topic pages load one page plus one lookahead article. Category/topic
intersections can evaluate multiple bounded relation pages. Batch reads must
finish before a cursor advances; incomplete reads fail rather than silently
skipping results. Latest listings keep creation-time ordering. Category-only,
unpublished, and OR-filter queries retain their existing paths.

Rating, publication, and category/topic mutations maintain relation metadata
transactionally. Snapshot guards reject concurrent stale updates. Account
erasure maintains the same metadata when removing reactions on surviving
articles. Existing relation keys and legacy pagination cursors remain usable.

## Deployment and activation

The current readers use the index directly. The readiness marker records completed verification
for operators and older deployments. For a restored database, keep traffic on the compatible release
until the backfill and index verification succeed.
Each deployment and production write requires explicit authorization.

1. Deploy the GSI and wait for it to become `ACTIVE`. Deploy API/background
   writers and stop older long-running writers. Keep the previous web reader until verification succeeds.
2. Review a dry run through the production scripts service:

   ```bash
   docker compose -f docker-compose.scripts.production.yml run --rm scripts-production \
     python scripts/backfill_topic_listing_index.py --production --repair-relations
   ```

   Review the counts for current, missing (create), incomplete (update), and obsolete (remove)
   relations. The repair scans the base table because older rows can lack a rating key.
   It accepts both `POST#id` and `POST#timestamp#id` when the stored article ID matches.
   Omitting `--repair-relations` retains the backfill-only behavior and leaves obsolete keys in place.

3. After review and authorization, pause article edits, voting and imports. Backfill all
   published relations, verify the complete GSI, and activate:

   ```bash
   docker compose -f docker-compose.scripts.production.yml run --rm scripts-production \
     python scripts/backfill_topic_listing_index.py --production --repair-relations --apply --activate
   ```

The script reloads each article and checks the article and relation snapshots in a single
transaction per changed article. An unexpected owner, a failed condition or too many changes
for one transaction blocks activation. Previously completed transactions can be rerun safely.
It does not modify article content, timestamps, publication state, or counters.
`--activate` requires `--apply` and rejects limited runs. If the
GSI differs from expected keys or ratings, activation fails; allow propagation
and rerun with edits still paused. Resume writes after verification.

Test initial and subsequent pages, latest/popular ordering, and category/topic
combinations after rollout. Local development must recreate its table with
`make recreate-local-dynamodb` after this schema change. No static asset or CDN
invalidation is needed for the index change.

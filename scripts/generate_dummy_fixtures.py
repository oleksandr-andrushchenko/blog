"""Populate a fresh local catalog. A seed repeats choices, not database IDs or clocks."""
import os
from pathlib import Path
from random import Random
from secrets import randbits, token_urlsafe
from uuid import uuid4

if __name__ == "__main__":
    os.environ.setdefault("STATIC_FILES_DIR", str(Path(__file__).resolve().parents[1] / "static"))

from account_deletion_service import PREFIX as DELETION_PREFIX
from app_config import is_prod
from api_utils import (
    create_article, create_article_comment, create_category, create_contact_message, create_topic_subscription,
    update_article, update_article_impression, update_article_status, update_category, update_dynamodb_item,
    update_topic, update_user, update_user_impression, update_user_status,
)
from article_dtos import (
    ArticleCommentDTO, ArticleDTO, ArticleImpressionAction, UpdateArticleDTO, UpdateArticleImpressionDTO,
    UpdateArticleStatusDTO, UpdateTopicDTO,
)
from basic_dtos import ContactMessageDTO
from backfill_site_statistics import rebuild as rebuild_site_statistics
from bookmark_service import set_bookmark
from category_dtos import UpdateCategoryDTO
from creator_click_service import record_creator_link_click
from direct_message_service import mark_direct_messages_read, send_direct_message
from direct_messages import DirectMessageDTO
from engagement_service import PUBLISH_CHANNELS, SHARE_CHANNELS, record_article_share
from query_dtos import ArticleStatus, UserStatus
from shared_utils import (
    Permission, add_dynamodb_put_transact, dynamodb_transact_write, find_topic, get_article,
    get_dummy_user_token, get_dynamodb_table, get_static_url, get_url, get_user, upsert_user_by_user_token, utc_now,
)
from site_notification_service import mark_site_notification_read, record_presence
from site_notifications import get_site_notifications
from topic_subscription_dtos import TopicSubscriptionDTO
from user_dtos import (
    BAN_DURATIONS_MS, UpdateUserDTO, UpdateUserImpressionDTO, UpdateUserStatusDTO, UserImpressionAction,
)


FIXTURE_TOPIC_DESCRIPTIONS = {
    'distributed-systems': 'Coordination, consistency, and partial failures across networked services',
    'event-driven': 'Event producers, consumers, delivery guarantees, and asynchronous workflows',
    'cloud-architecture': 'Cloud service choices, resource boundaries, and deployment trade-offs',
    'databases': 'Data modeling, indexing, transactions, replication, and persistence choices',
    'devops': 'Automated delivery, operational ownership, and feedback from running systems',
    'software-design': 'Component boundaries, abstractions, dependencies, and maintainable software',
    'observability': 'Logs, metrics, traces, and evidence for understanding production behavior',
    'reliability': 'Failure handling, recovery, redundancy, and dependable service operation',
    'api-design': 'Service contracts, resource modeling, compatibility, and API behavior',
    'backend': 'Server-side application logic, persistence, and service integration',
    'frontend': 'Browser interfaces, client state, rendering, and communication with services',
    'testing': 'Validation strategies, isolated fixtures, and regression coverage for software systems',
    'security': 'Identity, permissions, data protection, and application threat boundaries',
    'performance': 'Latency, throughput, bottlenecks, and efficient resource use',
    'automation': 'Repeatable workflows for provisioning, delivery, and operational tasks',
    'containers': 'Application packaging, runtime isolation, and container deployment',
    'kubernetes': 'Container scheduling, service networking, workload scaling, and recovery',
    'serverless': 'Event-driven execution and managed infrastructure for applications',
    'messaging': 'Queues, brokers, event streams, ordering, and message processing',
    'networking': 'Addressing, routing, connections, and communication protocols',
    'data-engineering': 'Data ingestion, transformation, pipelines, and reliable processing',
    'machine-learning': 'Model training, evaluation, prediction, and application integration',
    'open-source': 'Shared software, dependencies, project maintenance, and contribution practices',
    'teamwork': 'Technical collaboration, ownership, documentation, and engineering coordination',
}

FIXTURE_DISTRIBUTED_SYSTEMS_GUIDE = {
    "meta_title": "Distributed Systems Design Guide",
    "long_description": (
        "A service call can fail while both services remain healthy. Design around partial failures by deciding "
        "how long a caller can wait and what it can safely do after a timeout.\n"
        "Make consistency and recovery requirements explicit before choosing a coordination mechanism."
    ),
    "use_cases": "Replicating data across regions, coordinating service workflows, and designing failover.",
    "engineering_tips": "Exercise delayed responses and lost acknowledgments before introducing retries.",
    "faq": [{
        "question": "What is a partial failure?",
        "answer": "Part of the system stops responding while the rest continues processing requests.",
    }],
    "resources": [{"title": "Example failure-mode checklist", "url": "https://example.com/distributed-systems/checklist"}],
    "official_url": "https://example.com/distributed-systems",
}

FIXTURE_EVENT_DRIVEN_GUIDE = {
    "meta_title": "Event-Driven Architecture Guide",
    "long_description": (
        "An event records something that happened. Consumers can react independently, which lets teams add "
        "workflows without making the producer wait for each one."
    ),
    "use_cases": "Updating search indexes, processing background jobs, and distributing change notifications.",
    "engineering_tips": "Test how consumers behave when the broker delivers the same event twice.",
    "faq": [{
        "question": "When should a consumer acknowledge an event?",
        "answer": "Acknowledge after recording the change durably so a crash does not lose the work.",
    }],
    "resources": [{"title": "Example event contract", "url": "https://example.com/events/contract"}],
    "official_url": "https://example.com/events",
}


def create_dummy_fixtures(req=None, *, minimal=False, seed=None) -> None:
    if is_prod():
        return
    rebuild_site_statistics(get_dynamodb_table(), apply=True)
    if seed is None:
        seed = randbits(64)
    print(f"Fixture seed: {seed}", flush=True)
    rng = Random(seed)
    created_articles = []
    created_users = []
    generated_image_filenames = [
        "aedecb19-0624-4dc0-a40a-226099cca935_640x640.webp",
        "a7ad8a2f-a10b-42ab-949a-2f0289b51198_640x640.webp",
        "bf170c2e-8569-464e-bd60-52007808d166_540x960.webp",
        "f1f76e3c-1e14-46a5-ac93-4318e28c462c_960x540.webp",
    ]
    used_user_names = {"John Doe"}
    used_article_titles = set()
    first_names = ["Lorem", "Ipsum", "Dolor", "Amet", "Consectetur", "Adipiscing", "Elit"]
    last_names = ["Systems", "Patterns", "Scalability", "Reliability", "Architecture", "Telemetry", "Networks"]
    title_openers = ["Designing", "Building", "Exploring", "Modeling", "Operating", "Scaling", "Evolving"]
    title_subjects = ["Reliable Event Pipelines", "Distributed Data Planes", "Resilient Service Boundaries", "Adaptive Storage Systems", "Observable Control Loops", "Fault Tolerant Workflows", "Composable Platform Primitives"]
    title_endings = ["with Practical Constraints", "for Fast-Growing Systems", "under Real-World Load", "from First Principles", "without Losing Simplicity", "for Teams That Ship"]
    fixture_topic_names = list(FIXTURE_TOPIC_DESCRIPTIONS)
    videos = ["8e0cfa67-ec77-4175-a26a-5c58f4876959.mp4", "414f4b09-0464-4df9-8909-b509f537d163.mp4"]
    fixture_categories = [
        ("system-design-fundamentals", "System Design Fundamentals", "Core system design concepts and foundational engineering principles."),
        ("architecture-patterns", "Architecture Patterns", "Reusable architectural approaches for structuring software systems."),
        ("distributed-systems", "Distributed Systems", "Coordination, consistency, and failure handling across distributed services."),
        ("databases-data", "Databases & Data", "Data modeling, persistence engines, indexing, and data platform trade-offs."),
        ("caching", "Caching", "Caching strategies, invalidation, and performance-oriented data access."),
        ("messaging-event-streaming", "Messaging & Event Streaming", "Queues, event streams, brokers, and asynchronous processing."),
        ("cloud-infrastructure", "Cloud & Infrastructure", "Cloud platforms, infrastructure design, and deployment foundations."),
        ("reliability-resilience", "Reliability & Resilience", "Fault tolerance, graceful degradation, recovery, and dependable system operation."),
        ("performance-scalability", "Performance & Scalability", "Capacity planning, latency reduction, and scaling techniques."),
        ("apis-communication", "APIs & Communication", "API design, service communication, protocols, and integration contracts."),
        ("security", "Security", "Identity, access control, threat modeling, and secure system architecture."),
        ("observability", "Observability", "Monitoring, logging, tracing, alerting, and production diagnostics."),
        ("system-design-examples", "System Design Examples", "Practical system design analyses and lessons from real implementations."),
        ("system-design-interviews", "System Design Interviews", "Interview frameworks, exercises, and techniques for communicating design decisions."),
        ("ai-llm-systems", "AI & LLM Systems", "Architecture for machine learning, generative AI, and large language model systems."),
        ("other", "Other", "System design topics that do not fit another category."),
    ]
    category_slugs = [slug for slug, _, _ in fixture_categories]
    content_openers = ["A useful starting point is", "The practical challenge is", "In a production system", "A resilient design keeps", "The simplest approach begins with", "Over time, teams discover that"]
    content_subjects = ["clear ownership", "small feedback loops", "explicit boundaries", "measurable failure modes", "repeatable deployments", "well-defined contracts", "careful capacity planning"]
    content_actions = ["reduces unnecessary coordination", "makes failures easier to isolate", "keeps operational work visible", "creates room for gradual change", "turns assumptions into testable decisions", "helps teams compare trade-offs"]
    content_endings = ["before the system becomes difficult to change.", "without hiding important constraints.", "while keeping the implementation understandable.", "even when traffic and team size increase.", "so the result remains useful beyond the first release."]

    def unique_user_name() -> str:
        while True:
            name = f"{rng.choice(first_names)} {rng.choice(last_names)}"
            if name not in used_user_names:
                used_user_names.add(name)
                return name

    def unique_article_title() -> str:
        while True:
            title = f"{rng.choice(title_openers)} {rng.choice(title_subjects)} {rng.choice(title_endings)}"
            if title not in used_article_titles:
                used_article_titles.add(title)
                return title

    def article_content(title, image, video, rich):
        paragraphs = []
        for _ in range(rng.randint(10, 16)):
            sentences = [
                f"{rng.choice(content_openers)} {rng.choice(content_subjects)} "
                f"{rng.choice(content_actions)} {rng.choice(content_endings)}"
                for _ in range(rng.randint(4, 7))
            ]
            paragraphs.append("<p>" + " ".join(sentences) + "</p>")
        content = "".join(paragraphs)
        while len(content) < 5000:
            sentence = ("<p>" + f"{rng.choice(content_openers)} {rng.choice(content_subjects)} "
                        f"{rng.choice(content_actions)} {rng.choice(content_endings)} "
                        f"{rng.choice(content_openers)} {rng.choice(content_subjects)} "
                        f"{rng.choice(content_actions)} {rng.choice(content_endings)}</p>")
            content += sentence
        if rich:
            content = (
                "<h2>Failure recovery</h2>" + content +
                "<h3>Retry budget</h3><ul><li>Set a deadline.</li><li>Cap retries.</li></ul>"
                "<pre><code>delay = min(limit, base * 2 ** attempt)</code></pre>"
                "<table><thead><tr><th>Result</th><th>Action</th></tr></thead>"
                "<tbody><tr><td>Timeout</td><td>Check the deadline</td></tr></tbody></table>"
                "<blockquote>What happens if the first attempt succeeded?</blockquote>"
            )
        if image:
            content = f'<img src="/{image}" alt="{title}">' + content
        if video:
            content += f'<p><a href="{get_static_url(None, video)}" rel="nofollow">Watch the sample clip</a></p>'
        return content

    def catalog_fields(slug, name, description, featured, full, image):
        fields = {"description": description.rstrip("."),
                  "meta_description": f"Explore {name} articles. {description.rstrip('.')}."}
        if featured:
            fields.update(featured)
        elif full:
            url = f"https://example.com/guides/{slug}"
            fields.update(
                meta_title=f"{name} Design Guide",
                long_description=f"{description.rstrip('.')}. Compare two designs under the same workload.",
                use_cases="Reviewing a design before rollout.\nPlanning a migration between services.",
                engineering_tips="Measure the baseline first.\nRepeat the measurement during a simulated outage.",
                faq=[{"question": f"Where should I start with {name}?",
                      "answer": "Sketch one request from entry to completion and identify each dependency."},
                     {"question": "How can I compare alternatives?",
                      "answer": "Use the same traffic sample and record latency and failure rates."}],
                resources=[{"title": f"{name} checklist", "url": url + "/checklist"},
                           {"title": "Sample workload", "url": url + "/workload"}],
                official_url=url,
            )
        if image:
            fields["image_filename"] = image
        return fields

    def variations(values, count):
        # Guarantee every variant before relying on chance for the remaining slots.
        choices = list(values) + rng.choices(values, k=count - len(values))
        rng.shuffle(choices)
        return choices

    root_user = upsert_user_by_user_token(get_dummy_user_token(), req=req)
    update_dynamodb_item((f"USER#{root_user.id}", "META"), {"permissions": [Permission.ROOT]})
    root_user.permissions = [Permission.ROOT]
    full_categories = rng.sample(category_slugs, len(category_slugs) // 2)
    covers = variations([None, None, *generated_image_filenames], len(category_slugs))
    for (slug, name, description), cover in zip(fixture_categories, covers):
        featured = slug == "distributed-systems"
        fields = catalog_fields(slug, name, description, FIXTURE_DISTRIBUTED_SYSTEMS_GUIDE if featured else None,
                                slug in full_categories, generated_image_filenames[3] if featured else cover)
        category = create_category(slug, name, fields["description"], root_user, req=req,
                                   meta_description=fields["meta_description"])
        missing = {key: value for key, value in fields.items() if not getattr(category, key, None)}
        if "image_filename" in missing:
            missing["image_action"] = "replace"
        if missing:
            update_category(category, UpdateCategoryDTO(**missing), root_user)

    # Keep the local login and p2–p4 identities while varying the optional profile fields.
    profiles = ["minimal", "links", "wallet", "full", "minimal", "links", "wallet"]
    rng.shuffle(profiles)
    for number, profile in enumerate(["full", *profiles], start=1):
        name = "John Doe" if number == 1 else unique_user_name()
        user = root_user if number == 1 else upsert_user_by_user_token(
            get_dummy_user_token(sub=f"p{number}", email=f"test{number}@example.com", name=name), req=req)
        fields = {}
        if profile != "minimal":
            fields.update(username="j-doe" if number == 1 else f"creator-{number}",
                          headline=rng.choice(["Software Engineer", "Platform Architect", "Database Engineer"]),
                          about=f"I write about {rng.choice(fixture_categories)[1]} and service operations.",
                          website=f"https://example.com/creator/{number}",
                          avatar_action="replace", avatar_filename=rng.choice(generated_image_filenames))
        if profile == "full":
            fields.update(address=rng.choice(["Seattle, WA", "Berlin, Germany", "Kyiv, Ukraine"]),
                          github_username=f"example-creator-{number}")
        if profile in ("full", "links"):
            fields["support_links"] = [
                {"id": "tips", "name": "Tips", "text": "Support my work", "url": f"https://example.com/tips/{number}"},
                {"id": "member", "name": "Membership", "url": f"https://example.com/member/{number}",
                 "show_on_user_page": False, "default_all_articles": False,
                 "default_categories": rng.sample(category_slugs, 3)},
            ]
        if profile in ("full", "wallet"):
            fields["crypto_wallets"] = [
                {"id": "demo", "currency": rng.choice(["BTC", "ETH"]), "network": "Local example",
                 "address": f"invalid-demo-wallet-{number}", "instructions": "Demo only. Do not send funds."},
                {"id": "extra", "currency": "USDC", "address": f"invalid-demo-extra-{number}",
                 "default_all_articles": False, "default_categories": rng.sample(category_slugs, 2),
                 "show_on_user_page": False},
            ]
        if number != 1:
            fields.update(notify_direct_messages=profile != "minimal", notify_topic_articles=profile != "wallet",
                          notify_article_comments=profile != "links", notify_article_shares=profile == "full",
                          notify_article_impressions=profile != "minimal", notify_user_impressions=profile != "wallet",
                          notify_article_bookmarks=profile != "links", notify_article_status=profile != "minimal")
        update_user(user, UpdateUserDTO(name=name, **fields), root_user, req)
        created_users.append(get_user(user.id))

    root_user = created_users[0]
    record_presence(root_user)
    subscriptions = [["observability"], [], ["event-driven"], ["databases", "reliability"]]
    subscriptions += [rng.sample(fixture_topic_names, count) for count in (1, 2, 3, 0)]
    for user, topics in zip(created_users, subscriptions):
        if topics:
            create_topic_subscription(TopicSubscriptionDTO(topics=topics), user, req=req)

    # Leave another page after the two distinct 40-card homepage feeds.
    published_target = len(fixture_topic_names) + 3 if minimal else 96
    # Cover both the indexing threshold and pagination for the featured guides.
    featured_count = 3 if minimal else 10
    categories = ["distributed-systems"] * featured_count + variations(category_slugs, published_target - featured_count)
    primary_topics = ["event-driven"] * featured_count + variations(fixture_topic_names, published_target - featured_count)
    rng.shuffle(categories)
    rng.shuffle(primary_topics)
    authors = []
    while len(authors) < published_target:
        authors.extend(rng.sample(created_users, len(created_users)))
    media = variations([None, None, *generated_image_filenames], published_target)
    clips = variations([*videos, *([None] * 10)], published_target)
    metadata = variations(["plain", "source", "dated", "generated", "both"], published_target)
    selection = ["inherit", "hidden", "selected"]
    rng.shuffle(selection)

    def topic_fields(slug, full, cover):
        label = {"api-design": "API Design", "devops": "DevOps"}.get(slug, slug.replace("-", " ").title())
        if slug == "event-driven":
            cover = generated_image_filenames[2]
        elif slug == "distributed-systems":
            cover = generated_image_filenames[3]
        featured = FIXTURE_EVENT_DRIVEN_GUIDE if slug == "event-driven" else None
        return {"name": label, **catalog_fields(slug, label, FIXTURE_TOPIC_DESCRIPTIONS[slug], featured, full, cover)}

    published_topics = set()
    for index in range(published_target + 6):
        published = index < published_target
        owner = authors[index] if published else rng.choice(created_users)
        topic = primary_topics[index] if published else rng.choice(fixture_topic_names)
        topics = [topic, *rng.sample([t for t in fixture_topic_names if t != topic], rng.randrange(3))]
        title = unique_article_title()
        variant = metadata[index % published_target]
        source = generation = None
        if variant in ("source", "dated", "both"):
            source = {"url": f"https://example.com/notes/{index}"}
            if variant != "source":
                source["published_at"] = rng.randint(1704067200000, 1735689600000)
        if variant in ("generated", "both"):
            generation = {"model": "local-example"}
            if variant == "both":
                generation.update(version="1.0", reasoning_effort=rng.choice(["low", "medium", "high"]))
        mode = selection[(index // len(created_users)) % len(selection)]
        providers = wallets = None
        if mode == "hidden":
            providers, wallets = [], []
        elif mode == "selected":
            providers = [owner.support_links[-1].id] if owner.support_links else []
            wallets = [owner.crypto_wallets[-1]["id"]] if owner.crypto_wallets else []
        article = create_article(ArticleDTO(
            title=title, topics=topics, category=categories[index] if published else rng.choice(category_slugs),
            content=article_content(title, media[index % published_target], clips[index % published_target], index % 2),
            source=source, generation=generation, support_providers=providers, support_wallets=wallets,
        ), owner)
        if generation:
            details = {slug: topic_fields(slug, True, rng.choice(generated_image_filenames))
                       for slug in topics if slug not in published_topics}
            if details:
                update_article(article, UpdateArticleDTO(topic_details=details), root_user, req)
        if published:
            update_article_status(article, UpdateArticleStatusDTO(status=ArticleStatus.PUBLISHED), root_user, req)
            published_topics.update(topics)
            created_articles.append(get_article(article.id))
        elif index >= published_target + 3:
            update_article_status(article, UpdateArticleStatusDTO(
                status=ArticleStatus.REJECTED, comment=rng.choice([
                    "Please include a worked example.", "Please cite the original measurement.",
                    "Explain the recovery steps before resubmitting.",
                ])), root_user, req, manual=True)

    full_topics = rng.sample(fixture_topic_names, len(fixture_topic_names) // 2)
    covers = variations([None, None, *generated_image_filenames], len(fixture_topic_names))
    for slug, cover in zip(fixture_topic_names, covers):
        fields = topic_fields(slug, slug in full_topics, cover)
        topic = find_topic(slug)
        if not topic:
            raise RuntimeError(f"Missing published fixture topic {slug}")
        missing = {key: value for key, value in fields.items() if not getattr(topic, key, None)}
        if topic.name == slug:
            missing["name"] = fields["name"]
        if missing:
            action = "replace" if "image_filename" in missing else "keep"
            update_topic(topic, UpdateTopicDTO(**missing, image_action=action), root_user, req)

    _seed_activity(created_users, created_articles, rng, req)
    for notification in get_site_notifications(root_user, limit=6)["notifications"][1::2]:
        mark_site_notification_read(root_user, notification["id"])

    # Standalone status examples have no queue entry or real account to erase.
    for state in ("pending", "complete"):
        code = token_urlsafe(32)
        receipt = {"state": state, "created_at": utc_now()}
        if state == "pending":
            receipt.update(phase="finish", user_id=f"fixture-{uuid4()}", version=uuid4().hex)
        else:
            receipt["completed_at"] = utc_now()
        writes = []
        add_dynamodb_put_transact(writes, (DELETION_PREFIX + code, "META"), receipt, new_pk_only=True)
        dynamodb_transact_write(writes)
        print(state, get_url(None, "account-deletion-status", code=code, absolute=True))

    for duration in BAN_DURATIONS_MS:
        identity = f"local-ban-{duration}"
        token = get_dummy_user_token(sub=identity, email=f"{identity}@example.com", name=f"Ban example {duration}")
        user = upsert_user_by_user_token(token, req=req)
        update_user_status(user, UpdateUserStatusDTO(
            status=UserStatus.BANNED, comment="Local moderation example", ban_duration=duration,
        ), root_user, req)


def _seed_activity(users, articles, rng, req):
    comments = [
        "This helped clarify the trade-offs. Thanks for writing it.",
        "How would you scale this design across regions?",
        "The section about operational limits is especially useful.",
        "What would you measure before rolling this out?",
    ]
    root, *peers = users
    rng.shuffle(peers)
    record_presence(peers[0])
    rng.shuffle(articles)
    owners = {user.id: user for user in users}
    for index, article in enumerate(articles):
        owner = owners[article.owner_id]
        readers = [user for user in users if user.id != owner.id]
        rng.shuffle(readers)
        count = index % 5
        for position, text in enumerate(rng.sample(comments, count)):
            comment = create_article_comment(article, ArticleCommentDTO(text=text), readers[position], req)
            if count >= 3 and position == 0:
                create_article_comment(article, ArticleCommentDTO(
                    text="Thanks for reading. I would start with a small traffic sample.", reply_to_id=comment.id,
                ), owner, req)
        for position, voter in enumerate(readers[:index % 4]):
            action = ArticleImpressionAction.LIKE if (index + position) % 3 else ArticleImpressionAction.DISLIKE
            update_article_impression(article, UpdateArticleImpressionDTO(action=action), voter, req)
        if index % 3 == 1:
            set_bookmark(root if owner.id != root.id else readers[0], article.id, True, req)
        if owner.support_links and article.support_providers != []:
            link_id = article.support_providers[0] if article.support_providers else owner.support_links[0].id
            record_creator_link_click(owner, link_id, article)
    record_creator_link_click(root, root.support_links[0].id)

    # Exercise local history and counters without contacting any publishing provider.
    channels = sorted(SHARE_CHANNELS)
    for channel, article in zip(channels, rng.sample(articles, len(channels))):
        publish = channel in PUBLISH_CHANNELS
        actor = owners[article.owner_id] if publish else rng.choice([None, *users])
        record_article_share(article, actor, channel, str(uuid4()), req,
                             published_at=utc_now() if publish else None,
                             post_url=f"https://example.com/demo/{channel}" if publish else None)

    reporter = next(user for user in peers[1:] if user.id != articles[0].owner_id)
    for target in (None, peers[0], articles[0]):
        create_contact_message(ContactMessageDTO(
            name=reporter.name, email=reporter.email, message="Local example for the moderation queue.",
        ), reporter if target else None, req=req, report_target=target)

    for index, peer in enumerate(peers[:3]):
        send_direct_message(root, peer.id, DirectMessageDTO(text=rng.choice(comments), message_id=str(uuid4())))
        last = send_direct_message(peer, root.id, DirectMessageDTO(
            text="Thanks for the feedback!\nI will add a worked example.", message_id=str(uuid4())))
        if index == 0:
            mark_direct_messages_read(root, peer.id, last["sk"])
    for actor in users:
        blocked = rng.choice([user for user in peers[3:] if user.id != actor.id])
        targets = [user for user in users if user.id not in (actor.id, blocked.id)]
        rng.shuffle(targets)
        for target in targets[:rng.randint(1, 3)]:
            update_user_impression(target, UpdateUserImpressionDTO(action=UserImpressionAction.FOLLOW), actor, req)
        update_user_impression(blocked, UpdateUserImpressionDTO(action=UserImpressionAction.BLOCK), actor, req)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Generate local catalog and community fixtures.")
    parser.add_argument("--minimal", action="store_true", help="Skip extra pagination volume")
    parser.add_argument("--seed", type=int, help="Reproduce fixture choices on a fresh table")
    args = parser.parse_args()
    create_dummy_fixtures(minimal=args.minimal, seed=args.seed)

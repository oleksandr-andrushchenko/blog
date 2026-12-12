from app_config import is_prod
from api_utils import (
    ArticleCommentDTO,
    ArticleDTO,
    ArticleImpressionAction,
    ArticleStatus,
    Permission,
    TopicSubscriptionDTO,
    UpdateArticleImpressionDTO,
    UpdateArticleStatusDTO,
    UpdateTopicDTO,
    UpdateUserDTO,
    UpdateUserImpressionDTO,
    UserImpressionAction,
    create_article,
    create_article_comment,
    create_category,
    create_topic_subscription,
    find_topic,
    get_dummy_user_token,
    update_article_impression,
    update_article_status,
    update_category,
    update_dynamodb_item,
    update_topic,
    update_user,
    update_user_impression,
    upsert_user_by_user_token,
)

from category_dtos import UpdateCategoryDTO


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


def create_dummy_fixtures(req=None) -> None:
    import random
    if is_prod():
        return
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
    fixture_topic_names = [
        "distributed-systems", "event-driven", "cloud-architecture", "databases",
        "devops", "software-design", "observability", "reliability", "api-design",
        "backend", "frontend", "testing", "security", "performance", "automation",
        "containers", "kubernetes", "serverless", "messaging", "networking",
        "data-engineering", "machine-learning", "open-source", "teamwork",
    ]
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
    unused_fixture_topics = fixture_topic_names.copy()
    content_openers = ["A useful starting point is", "The practical challenge is", "In a production system", "A resilient design keeps", "The simplest approach begins with", "Over time, teams discover that"]
    content_subjects = ["clear ownership", "small feedback loops", "explicit boundaries", "measurable failure modes", "repeatable deployments", "well-defined contracts", "careful capacity planning"]
    content_actions = ["reduces unnecessary coordination", "makes failures easier to isolate", "keeps operational work visible", "creates room for gradual change", "turns assumptions into testable decisions", "helps teams compare trade-offs"]
    content_endings = ["before the system becomes difficult to change.", "without hiding important constraints.", "while keeping the implementation understandable.", "even when traffic and team size increase.", "so the result remains useful beyond the first release."]

    def unique_user_name() -> str:
        while True:
            name = f"{random.choice(first_names)} {random.choice(last_names)}"
            if name not in used_user_names:
                used_user_names.add(name)
                return name

    def unique_article_title() -> str:
        while True:
            title = f"{random.choice(title_openers)} {random.choice(title_subjects)} {random.choice(title_endings)}"
            if title not in used_article_titles:
                used_article_titles.add(title)
                return title
    def random_article_topics() -> list[str]:
        required_topic = unused_fixture_topics.pop(random.randrange(len(unused_fixture_topics))) if unused_fixture_topics else None
        available_topics = [topic for topic in fixture_topic_names if topic != required_topic]
        extra_topics = random.sample(available_topics, random.randint(0, 2))
        return [required_topic, *extra_topics] if required_topic else random.sample(fixture_topic_names, random.randint(1, 3))

    def random_figure(alt: str) -> str:
        if random.random() >= 0.5:
            return ""
        filename = random.choice(generated_image_filenames)
        return f"<img src=\"/{filename}\" alt=\"{alt}\">"

    def random_article_content(alt: str) -> str:
        paragraphs = []
        for _ in range(random.randint(10, 16)):
            sentences = [
                f"{random.choice(content_openers)} {random.choice(content_subjects)} "
                f"{random.choice(content_actions)} {random.choice(content_endings)}"
                for _ in range(random.randint(4, 7))
            ]
            paragraphs.append("<p>" + " ".join(sentences) + "</p>")
        content = "".join(paragraphs)
        while len(content) < 5000:
            sentence = ("<p>" + f"{random.choice(content_openers)} {random.choice(content_subjects)} "
                        f"{random.choice(content_actions)} {random.choice(content_endings)} "
                        f"{random.choice(content_openers)} {random.choice(content_subjects)} "
                        f"{random.choice(content_actions)} {random.choice(content_endings)}</p>")
            content += sentence
        return random_figure(alt) + content

    user_token = get_dummy_user_token()
    root_user = upsert_user_by_user_token(user_token, req=req)
    created_users.append(root_user)
    update_dynamodb_item((f"USER#{root_user.id}", "META"), {"permissions": [Permission.ROOT]})
    root_user.permissions = [Permission.ROOT]
    for slug, name, description in fixture_categories:
        category = create_category(slug, name, description.removesuffix('.'), root_user, req=req,
                                   meta_description=f"Explore {name} articles. {description}")
        copy = {"description": description.removesuffix('.'),
                "meta_description": f"Explore {name} articles. {description}"}
        if slug == "distributed-systems":
            copy.update(FIXTURE_DISTRIBUTED_SYSTEMS_GUIDE)
        missing = {key: value for key, value in copy.items() if not getattr(category, key, '')}
        if slug == "distributed-systems" and not category.image_filename:
            missing.update(image_action="replace",
                           image_filename="f1f76e3c-1e14-46a5-ac93-4318e28c462c_960x540.webp")
        if missing:
            update_category(category, UpdateCategoryDTO(**missing), root_user)
    update_user_dto = UpdateUserDTO(
        name="John Doe",
        avatar_action="replace",
        avatar_filename="aedecb19-0624-4dc0-a40a-226099cca935_640x640.webp",
        username="j-doe",
        headline="Software Engineer",
        website="https://example.com",
        about=("Lorem Ipsum is simply dummy text of the printing and typesetting industry. Lorem Ipsum has been the "
               "industry's standard dummy text ever since the 1500s, when an unknown printer took a galley of type "
               "and scrambled it to make a type specimen book. It has survived not only five centuries, but also the "
               "leap into electronic typesetting, remaining essentially unchanged. It was popularised in the 1960s "
               "with the release of Letraset sheets containing Lorem Ipsum passages, and more recently with desktop "
               "publishing software like Aldus PageMaker including versions of Lorem Ipsum."),
        address="1600 Pennsylvania Ave NW, Washington, DC 20500"
    )
    update_user(root_user, update_user_dto, root_user, req)
    user_token3 = get_dummy_user_token(sub="p3", email="test3@example.com")
    user3 = upsert_user_by_user_token(user_token3, req=req)
    created_users.append(user3)
    update_user(user3, UpdateUserDTO(
        name=unique_user_name(),
        avatar_action="delete",
    ), root_user, req)
    user_token4 = get_dummy_user_token(sub="p4", email="test4@example.com")
    user4 = upsert_user_by_user_token(user_token4, req=req)
    created_users.append(user4)
    update_user(user4, UpdateUserDTO(
        name=unique_user_name(),
        avatar_action="replace",
        avatar_filename="aedecb19-0624-4dc0-a40a-226099cca935_640x640.webp",
    ), root_user, req)
    user4.avatar_filename = "aedecb19-0624-4dc0-a40a-226099cca935_640x640.webp"
    create_topic_subscription(TopicSubscriptionDTO(topics=["observability"]), root_user, req=req)
    create_topic_subscription(TopicSubscriptionDTO(topics=["event-driven"]), user3, req=req)
    create_topic_subscription(TopicSubscriptionDTO(topics=["databases", "reliability"]), user4, req=req)

    articles = [
        ArticleDTO(
            title=unique_article_title(),
            content=random_article_content("Message Queues Explained: Producers, Consumers, and Brokers"),
            topics=random_article_topics(),
            category=random.choice(category_slugs),
        ),
        ArticleDTO(
            title=unique_article_title(),
            content=random_article_content("Event-Driven Architecture: Connecting Services with Events"),
            topics=random_article_topics(),
            category=random.choice(category_slugs),
        ),
        ArticleDTO(
            title=unique_article_title(),
            content=random_article_content("Designing Reliable Distributed Systems"),
            topics=random_article_topics(),
            category=random.choice(category_slugs),
        ),
    ]
    for article in articles:
        created_article = create_article(article, root_user)
        update_article_status(created_article, UpdateArticleStatusDTO(status=ArticleStatus.PUBLISHED), root_user, req)
        created_articles.append(created_article)
    user_token2 = get_dummy_user_token(sub="p2", email="test2@example.com", name=unique_user_name())
    user2 = upsert_user_by_user_token(user_token2, req=req)
    created_users.append(user2)
    update_user(user2, UpdateUserDTO(
        name=user2.name,
        avatar_action="delete",
    ), root_user, req)
    articles = [
        ArticleDTO(
            title=unique_article_title(),
            content=random_article_content("Scaling Systems: From a Single Service to a Platform"),
            topics=random_article_topics(),
            category=random.choice(category_slugs),
        ),
        ArticleDTO(
            title=unique_article_title(),
            content=random_article_content("Distributed systems fixture article"),
            topics=random_article_topics(),
            category=random.choice(category_slugs),
        ),
        ArticleDTO(
            title=unique_article_title(),
            content=random_article_content("Platform architecture fixture article"),
            topics=random_article_topics(),
            category=random.choice(category_slugs),
        ),
    ]
    for article in articles:
        created_article = create_article(article, user2)
        update_article_status(created_article, UpdateArticleStatusDTO(status=ArticleStatus.PUBLISHED), root_user, req)
        created_articles.append(created_article)

    # Add enough published articles to exercise sitemap generation with a larger dataset.
    for article_index in range(len(created_articles), 75):
        topics = random_article_topics()
        category = random.choice(category_slugs)
        if article_index < 9:
            # Give both example detail pages published articles above the indexing cutoff.
            topics = ["event-driven", *[topic for topic in topics if topic != "event-driven"][:2]]
            category = "distributed-systems"
        generated_article = create_article(ArticleDTO(
            title=unique_article_title(),
            content=random_article_content("Generated fixture article"),
            topics=topics,
            category=category,
        ), root_user)
        update_article_status(
            generated_article,
            UpdateArticleStatusDTO(status=ArticleStatus.PUBLISHED),
            root_user,
            req,
        )
        created_articles.append(generated_article)

    for topic_slug, image_filename in [
        ("distributed-systems", "f1f76e3c-1e14-46a5-ac93-4318e28c462c_960x540.webp"),
        ("event-driven", "bf170c2e-8569-464e-bd60-52007808d166_540x960.webp"),
    ]:
        topic = find_topic(topic_slug)
        update_topic(topic, UpdateTopicDTO(
            image_action="replace",
            image_filename=image_filename,
        ), root_user, req)
        topic.image_filename = image_filename

    # Publication creates topic records; enrich them through the same admin service as the editor.
    for slug in fixture_topic_names:
        topic = find_topic(slug)
        if not topic:
            continue
        label = {'api-design': 'API Design', 'devops': 'DevOps'}.get(slug, slug.replace('-', ' ').title())
        copy = {"description": FIXTURE_TOPIC_DESCRIPTIONS[slug],
                "meta_description": f"Explore {label} articles. {FIXTURE_TOPIC_DESCRIPTIONS[slug]}."}
        if slug == "event-driven":
            copy.update(FIXTURE_EVENT_DRIVEN_GUIDE)
        changes = {key: value for key, value in copy.items() if not getattr(topic, key, '')}
        if topic.name == slug:
            changes['name'] = label
        if changes:
            update_topic(topic, UpdateTopicDTO(**changes, image_action="keep"), root_user, req)

    comment_texts = [
        "This helped clarify the trade-offs. Thanks for writing it.",
        "Good walkthrough. I would like to see more examples around scaling this design.",
        "The section about operational limits is especially useful.",
        "Nice article. The diagrams and constraints make the approach easier to follow.",
    ]
    for article_index, article in enumerate(created_articles):
        commenters = [user for user in created_users if user.id != article.owner_id]
        for comment_index, user in enumerate(commenters[:2]):
            text = comment_texts[(article_index + comment_index) % len(comment_texts)]
            create_article_comment(article, ArticleCommentDTO(text=text), user, req)

    # Seed article feedback through the same impression flow used by the API.
    # Each article gets a random, unique subset of the available users as voters.
    for article in created_articles:
        voters = random.sample(created_users, k=random.randint(0, len(created_users)))
        for user in voters:
            update_article_impression(article, UpdateArticleImpressionDTO(
                action=random.choice([
                    ArticleImpressionAction.LIKE,
                    ArticleImpressionAction.DISLIKE,
                ])), user, req)

    for user in created_users:
        for user2 in created_users:
            if user.id != user2.id:
                update_user_impression(user, UpdateUserImpressionDTO(
                    action=UserImpressionAction.FOLLOW if random.random() < .5 else UserImpressionAction.BLOCK), user2,
                                       req)
    unpublished_articles = [
        ArticleDTO(
            title=unique_article_title(),
            content=random_article_content("Unpublished fixture article"),
            topics=random_article_topics(),
            category=random.choice(category_slugs),
        ),
        ArticleDTO(
            title=unique_article_title(),
            content=random_article_content("Unpublished fixture article"),
            topics=random_article_topics(),
            category=random.choice(category_slugs),
        ),
        ArticleDTO(
            title=unique_article_title(),
            content=random_article_content("Unpublished fixture article"),
            topics=random_article_topics(),
            category=random.choice(category_slugs),
        ),
    ]
    for article in unpublished_articles:
        create_article(article, user2)
    rejected_articles = [
        ArticleDTO(
            title=unique_article_title(),
            content=random_article_content("Rejected fixture article"),
            topics=random_article_topics(),
            category=random.choice(category_slugs),
        ),
        ArticleDTO(
            title=unique_article_title(),
            content=random_article_content("Rejected fixture article"),
            topics=random_article_topics(),
            category=random.choice(category_slugs),
        ),
        ArticleDTO(
            title=unique_article_title(),
            content=random_article_content("Rejected fixture article"),
            topics=random_article_topics(),
            category=random.choice(category_slugs),
        ),
    ]
    for article in rejected_articles:
        created_article = create_article(article, user3)
        update_article_status(created_article,
                              UpdateArticleStatusDTO(status=ArticleStatus.REJECTED, comment="Some rejection reason"),
                              root_user, req)


if __name__ == "__main__":
    create_dummy_fixtures()

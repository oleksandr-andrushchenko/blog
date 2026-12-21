import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

project_root = Path(os.getenv("PROJECT_ROOT", Path(__file__).parents[1]))
sys.path.insert(0, str(project_root / "shared"))
sys.path.insert(0, str(project_root / "web-lambda"))

previous_cwd = os.getcwd()
os.chdir(project_root / "shared")
import shared_utils
import related_articles
import web_utils
from article_dtos import ArticleDTO, UpdateArticleDTO
from query_dtos import ArticleListingQueryDTO, ArticleQueryDTO
from validation import normalize_slug
os.chdir(previous_cwd)


def test_article_html_sanitizer_keeps_allowed_elements_and_drops_unsafe_markup():
    html = '<h2 id="overview">Overview</h2><p onclick="bad()">Example <strong>text</strong></p><script>bad()</script>'

    assert shared_utils.sanitize_forbidden_html(html) == (
        '<h2 id="overview">Overview</h2><p>Example <strong>text</strong></p>'
    )


def test_homepage_statistics_require_initialized_totals(monkeypatch):
    from site_statistics import get_site_statistics

    record = {"users_count": 2}
    monkeypatch.setattr(shared_utils, "get_dynamodb_item", lambda pk, sk, **kwargs: record)
    assert get_site_statistics() is None
    record.update(initialized=True, published_articles_count=12, categories_count=4, topics_count=9)
    assert get_site_statistics().published_articles_count == 12
    assert get_site_statistics().users_count == 2


def test_publication_counts_new_directory_topics_once(monkeypatch):
    from site_statistics import KEY

    monkeypatch.setattr(shared_utils, "batch_read_items", lambda keys, **kwargs: [
        {"pk": "POST_TAG#existing", "tag_type_pk": "POST_TAG"},
    ])
    writes = []
    shared_utils.add_increase_topics_rating_transact(writes, ["existing", "new"], 123)
    shared_utils.add_update_category_published_count_transact(writes, "systems", 1, 123)
    statistics, = (write["Update"] for write in writes if write["Update"]["Key"] == KEY)
    values = statistics["ExpressionAttributeValues"]
    assert values[":delta_topics_count"] == values[":delta_published_articles_count"] == 1
    assert values[":delta_revision"] == 1
    topic_updates = {write["Update"]["Key"]["pk"]: write["Update"] for write in writes}
    assert "attribute_not_exists" in topic_updates["POST_TAG#new"]["ConditionExpression"]
    assert ":topic_type_pk" in topic_updates["POST_TAG#existing"]["ConditionExpression"]


def test_catalog_preview_excludes_private_stale_and_duplicate_articles(monkeypatch):
    def article(article_id, status="published", topics=("sample",)):
        return SimpleNamespace(id=article_id, category="data", topics=topics, status=status, offset=None)

    candidates = [article("public"), article("private", status="unpublished"),
                  article("stale", topics=("other",)), article("public")]
    monkeypatch.setattr(shared_utils, "get_articles", lambda query, *, cards_only: candidates)
    preview = shared_utils.get_catalog_article_page(ArticleQueryDTO(topics=["sample"], type="popular"))
    assert [entry.id for entry in preview] == ["public"]


def test_catalog_recent_topic_page_preserves_order_and_read_cursor(monkeypatch):
    def article(identifier, rating, offset=None, status="published"):
        return SimpleNamespace(id=identifier, rating=rating, topics=["sample"], status=status, offset=offset)

    calls = []

    def read(query, *, cards_only):
        assert cards_only
        calls.append((query.limit, query.offset))
        if query.offset is None:
            return [article("recent", 1), article("draft", 2, "refill", "unpublished")]
        return [article("popular", 4, "next")]

    monkeypatch.setattr(shared_utils, "get_articles", read)
    query = ArticleQueryDTO(topics=["sample"], limit=2)
    page = shared_utils.get_catalog_article_page(query)
    assert calls == [(2, None), (1, "refill")]
    assert [(item.id, item.offset) for item in page] == [("recent", None), ("popular", "next")]
    assert query.offset is None


def test_article_category_uses_valid_slug():
    content = "x" * 5_000
    article_dto = ArticleDTO(
        title="Example",
        content=content,
        topics=["example"],
        category="distributed-systems",
    )
    assert article_dto.category == "distributed-systems"

    try:
        UpdateArticleDTO(category="Invalid category")
    except ValueError as exc:
        assert "unsupported article category" in str(exc)
    else:
        raise AssertionError("invalid categories must be rejected")


@pytest.mark.parametrize("title", ["...", "___--", "😀😀", "Bad\x00title", "Bad\ud800title", "Bad\ufffdtitle"])
def test_article_titles_reject_empty_slugs_and_invalid_text(title):
    with pytest.raises(ValueError):
        ArticleDTO(title=title, content="x" * 5000, topics=["valid"], category="distributed-systems")
    with pytest.raises(ValueError):
        UpdateArticleDTO(title=title)


def test_new_slugs_normalize_separators_and_preserve_unicode_and_legacy_topic_keys():
    dto = ArticleDTO(title="  Café___-- Привіт --  ", content="x" * 5000,
                     topics=["  Cloud___--Design  ", "Café"], category="distributed-systems")
    assert normalize_slug(dto.title) == "café-привіт"
    assert dto.topics == ["cloud-design", "café"]
    assert shared_utils.sanitize_topics(["legacy__topic--", "Привіт"]) == ["legacy__topic--", "привіт"]
    assert shared_utils.topic_subscription_key(["legacy__topic--"]) == "legacy__topic--"


@pytest.mark.parametrize("topic", ["bad\x00tag", "bad\ufffdtag", "bad\ud800tag"])
def test_new_article_topics_reject_invalid_text(topic):
    with pytest.raises(ValueError):
        UpdateArticleDTO(topics=[topic])


def article(article_id, topics, rating, offset=None):
    return SimpleNamespace(
        id=article_id,
        topics=topics,
        rating=rating,
        status="published",
        offset=offset,
    )


def test_popular_articles_by_topics_continues_past_page_without_matches(monkeypatch):
    pages = {
        None: [article("global-1", ["databases"], 30, "next-page")],
        "next-page": [article("aws-1", ["aws"], 20)],
    }
    offsets = []

    def get_popular_articles(query, cur_user):
        offsets.append(query.offset)
        return pages[query.offset]

    monkeypatch.setattr(shared_utils, "get_popular_articles", get_popular_articles)

    result = shared_utils.get_popular_articles_by_topics(ArticleQueryDTO(topics=["aws"], limit=10), or_mode=True)

    assert [item.id for item in result] == ["aws-1"]
    assert offsets == [None, "next-page"]


def test_popular_articles_by_topics_uses_last_match_as_pagination_cursor(monkeypatch):
    page = [
        article("global-1", ["databases"], 30),
        article("aws-1", ["aws"], 20),
        article("aws-2", ["aws"], 10),
        article("aws-3", ["aws"], 5, "end-of-query-page"),
    ]
    monkeypatch.setattr(shared_utils, "get_popular_articles", lambda query, cur_user: page)

    result = shared_utils.get_popular_articles_by_topics(ArticleQueryDTO(topics=["aws"], limit=2), or_mode=True)

    assert [item.id for item in result] == ["aws-1", "aws-2"]
    assert shared_utils.decode_offset(result[-1].offset) == {
        "pk": "POST#aws-2",
        "sk": "META",
        "post_status_pk": "POST#published",
        "rating_sk": 10,
    }


def test_popular_topic_filter_clears_consumed_page_cursors(monkeypatch):
    pages = {
        None: [article("aws-1", ["aws"], 30, "next-page")],
        "next-page": [article("unrelated", ["databases"], 20, "last-page")],
        "last-page": [],
    }
    offsets = []

    def fetch(query, user):
        offsets.append(query.offset)
        return pages[query.offset]

    monkeypatch.setattr(shared_utils, "get_popular_articles", fetch)
    result = shared_utils.get_popular_articles_by_topics(ArticleQueryDTO(topics=["aws"], limit=2), or_mode=True)

    assert [value.id for value in result] == ["aws-1"]
    assert result[-1].offset is None
    assert offsets == [None, "next-page", "last-page"]


def test_topics_batch_in_caller_order_and_resolve_old_slugs(monkeypatch):
    calls = []

    def batch(keys, **kwargs):
        calls.append(keys)
        return [{"pk": "POST_TAG#db", "sk": "META", "tag_name_sk": "db", "rating_sk": 1}]

    monkeypatch.setattr(web_utils, "batch_read_items", batch)
    monkeypatch.setattr(web_utils, "find_topic", lambda slug: SimpleNamespace(slug="new") if slug == "old" else None)
    assert web_utils.get_topics_by_slugs([]) == []
    topics = web_utils.get_topics_by_slugs(["old", "missing", "db", "db"])
    assert calls == [[{"pk": f"POST_TAG#{slug}", "sk": "META"} for slug in ("old", "missing", "db")]]
    assert [topic.slug if topic else None for topic in topics] == ["new", None, "db", "db"]


def test_categories_batch_in_caller_order_and_skip_missing_rows(monkeypatch):
    calls = []

    def batch(keys, **kwargs):
        calls.append(keys)
        return [{"pk": "CATEGORY", "sk": slug, "name": slug.title()} for slug in ("web", "data")]

    monkeypatch.setattr(web_utils, "batch_read_items", batch)
    assert web_utils.get_categories_by_slugs([]) == []
    categories = web_utils.get_categories_by_slugs(["deleted", "data", "web"])
    assert calls == [[{"pk": "CATEGORY", "sk": slug} for slug in ("deleted", "data", "web")]]
    assert [category.name for category in categories] == ["Data", "Web"]


@pytest.mark.parametrize("focus,exists", [
    (None, False),
    ("malformed", False),
    ("123#deleted", False),
    ("123#older", True),
])
def test_article_comments_start_at_existing_focus_only(monkeypatch, focus, exists):
    post = SimpleNamespace(id="post", comments_count=60)
    comments = [SimpleNamespace(id=focus if exists else "456#latest")]
    reads = []
    queries = []

    def lookup(pk, sk):
        reads.append((pk, sk))
        return {"pk": pk, "sk": sk} if exists else None

    def query(**kwargs):
        queries.append(kwargs["key_condition_expr"])
        return comments

    monkeypatch.setattr(shared_utils, "get_dynamodb_item", lookup)
    monkeypatch.setattr(shared_utils, "query_dynamodb_items", query)
    assert shared_utils.get_article_comments(post, focus=focus) is comments
    assert reads == ([("POST#post", "COMMENT#" + focus)] if focus and "#" in focus else [])
    key = shared_utils.Key("sk")
    bounds = key.between("COMMENT#", "COMMENT#" + focus) if exists else key.begins_with("COMMENT#")
    assert queries == [shared_utils.Key("pk").eq("POST#post") & bounds]


def test_homepage_comments_use_one_projected_query(monkeypatch):
    queries = []
    row = {"id": "comment", "user_id": "reader", "user_username": "reader-slug", "user_name": "Reader",
           "post_id": "article", "post_user_id": "owner", "post_user_slug": "owner-slug",
           "post_title": "Title", "comment_post_slug": "title", "text": "Hello", "created_at": 1}

    def query(**kwargs):
        queries.append(kwargs)
        return {"Items": [row, dict(row, post_user_id=None)], "LastEvaluatedKey": {"pk": "next"}}

    monkeypatch.setattr(web_utils, "query_dynamodb_table", query)
    comment, = web_utils.get_latest_article_comments()
    assert len(queries) == 1
    assert queries[0]["index_name"] == "POST_COMMENTS_BY_CREATED_AT"
    assert queries[0]["limit"] == 3
    assert queries[0]["scan_index_forward"] is False
    assert set(row) <= set(queries[0]["projection_names"].values())
    assert comment.get_user().username == "reader-slug"
    assert comment.get_article().user_slug == "owner-slug"
    assert comment.get_article().owner_id == "owner"
    assert comment.get_article().status is None


def test_related_articles_query_each_topic_and_batch_load_candidates(monkeypatch):
    current = article("current", ["aws", "python"], 40)
    candidates = [
        article("related-1", ["aws"], 30),
        article("related-2", ["aws", "python"], 20),
    ]
    captured_queries = []
    captured_batch_ids = []

    def get_article_ids_by_topic(topic, limit, offset=None):
        captured_queries.append((topic, limit))
        return {
            "aws": ["current", "related-1", "related-2"],
            "python": ["current", "related-2"],
        }[topic], None

    def get_articles_by_ids(article_ids):
        captured_batch_ids.extend(article_ids)
        return [candidate for candidate in candidates if candidate.id in article_ids]

    monkeypatch.setattr(related_articles, "_get_article_ids_by_topic", get_article_ids_by_topic)
    monkeypatch.setattr(related_articles, "_get_articles_by_ids", get_articles_by_ids)

    result = asyncio.run(related_articles.get_related_articles(current, limit=2))

    assert [item.id for item in result] == ["related-2", "related-1"]
    assert sorted(captured_queries) == [("aws", 3), ("python", 3)]
    assert captured_batch_ids == ["related-1", "related-2"]


def test_related_article_batch_read_retries_unprocessed_keys(monkeypatch):
    unprocessed_key = {"pk": "POST#related-2", "sk": "META"}

    class Client:
        def __init__(self):
            self.requests = []

        def batch_get_item(self, RequestItems):
            self.requests.append(RequestItems)
            if len(self.requests) == 1:
                return {
                    "Responses": {"articles": [{"id": "related-1"}]},
                    "UnprocessedKeys": {"articles": {"Keys": [unprocessed_key]}},
                }
            return {
                "Responses": {"articles": [{"id": "related-2"}]},
                "UnprocessedKeys": {},
            }

    client = Client()
    table = SimpleNamespace(name="articles", meta=SimpleNamespace(client=client))
    monkeypatch.setattr(related_articles, "get_dynamodb_table", lambda: table)
    monkeypatch.setattr(related_articles, "article_from_dynamodb", lambda item: item["id"])

    result = related_articles._get_articles_by_ids(["related-1", "related-2"])

    assert result == ["related-1", "related-2"]
    assert client.requests[1] == {"articles": {"Keys": [unprocessed_key]}}


def test_related_batch_read_does_not_advance_past_unprocessed_keys(monkeypatch):
    key = {"pk": "POST#pending", "sk": "META"}
    client = SimpleNamespace(batch_get_item=lambda **kwargs: {
        "Responses": {}, "UnprocessedKeys": {"articles": {"Keys": [key]}},
    })
    monkeypatch.setattr(related_articles, "get_dynamodb_table", lambda: SimpleNamespace(
        name="articles", meta=SimpleNamespace(client=client)))
    monkeypatch.setattr(related_articles.time, "sleep", lambda delay: None)
    with pytest.raises(RuntimeError, match="unprocessed"):
        related_articles._get_articles_by_ids(["pending"])


def test_related_pagination_keeps_candidates_and_deduplicates_later_topic_pages(monkeypatch):
    current = article('source', ['a', 'b'], 0)
    items = {
        'source': current, 'a1': article('a1', ['a'], 10), 'a2': article('a2', ['a'], 20),
        'shared': article('shared', ['a', 'b'], 5), 'b1': article('b1', ['b'], 30),
        'b2': article('b2', ['b'], 40), 'draft': article('draft', ['a'], 100),
        'unrelated': article('unrelated', ['other'], 200),
    }
    items['draft'].status = 'unpublished'
    streams = {'a': ['source', 'a1', 'draft', 'unrelated', 'a2', 'shared'],
               'b': ['shared', 'b1', 'b2', 'a1']}
    queries = []

    def read_topic(topic, limit, offset=None):
        queries.append(topic)
        start = int(offset['sk'].split('#')[1]) if offset else 0
        end = min(start + limit, len(streams[topic]))
        next_key = {'pk': f'POST_TAG_COMBO#{topic}', 'sk': f'POST#{end}#cursor'} if end < len(streams[topic]) else None
        return streams[topic][start:end], next_key

    monkeypatch.setattr(related_articles, '_get_article_ids_by_topic', read_topic)
    monkeypatch.setattr(related_articles, '_get_articles_by_ids', lambda ids: [items[key] for key in ids])
    seen, offset = [], None
    for _ in range(5):
        page = asyncio.run(related_articles.get_related_articles(current, limit=2, offset=offset))
        assert page
        seen.extend(item.id for item in page)
        offset = page[-1].offset
        if offset is None:
            break
        state = shared_utils.decode_offset(offset)
        assert set(state) == {'article_id', 'topics', 'positions', 'pending'}
        assert len(state['pending']) <= 6
    assert offset is None
    assert len(seen) == len(set(seen)) == 5
    assert set(seen) == {'a1', 'a2', 'shared', 'b1', 'b2'}
    assert sorted(queries) == ['a', 'a', 'b', 'b']


@pytest.mark.parametrize('state', [
    [], {'article_id': 'other', 'topics': ['a'], 'positions': {'a': None}, 'pending': []},
    {'article_id': 'source', 'topics': ['a'], 'positions': {'a': {'pk': 'POST_TAG_COMBO#other', 'sk': 'POST#1#p'}},
     'pending': []},
    {'article_id': 'source', 'topics': ['a'], 'positions': {'a': None}, 'pending': [['bad']]},
])
def test_related_cursors_reject_other_scopes_and_invalid_state(state):
    import base64
    import json
    offset = base64.urlsafe_b64encode(json.dumps(state).encode()).decode()
    with pytest.raises(ValueError, match='cursor'):
        asyncio.run(related_articles.get_related_articles(article('source', ['a'], 0), offset=offset))


def test_popular_topic_partition_ranking_paginates_ties_and_skips_stale_members(monkeypatch):
    from boto3.dynamodb.conditions import ConditionExpressionBuilder

    matches = {item.id: item for item in [
        article("a", ["aws", "python"], 10), article("b", ["aws", "python"], 20),
        article("c", ["aws", "python"], 20), article("d", ["aws", "python"], 5),
        article("hidden", ["aws", "python"], 100), article("wrong-topic", ["aws"], 999),
    ]}
    matches["hidden"].status = "unpublished"
    calls = []
    batches = []
    order = ["wrong-topic", "hidden", "missing", "c", "b", "a", "d"]
    rows = [{"pk": "POST_TAG_COMBO#aws#python", "sk": f"POST#123#{key}", "post_id": key,
             "tag_rating_sk": shared_utils.topic_rating_key(matches[key].rating if key in matches else 99, key)}
            for key in order]

    def query(**params):
        calls.append(params)
        cursor = params.get("ExclusiveStartKey")
        start = order.index(cursor["sk"].split("#")[-1]) + 1 if cursor else 0
        end = start + params["Limit"]
        page = {"Items": rows[start:end]}
        if end < len(rows):
            page["LastEvaluatedKey"] = {k: rows[end - 1][k] for k in ("pk", "sk", "tag_rating_sk")}
        return page

    def batch(**params):
        keys = params["RequestItems"]["catalog"]["Keys"]
        batches.append(keys)
        return {"Responses": {"catalog": [vars(matches[key["pk"][5:]]) for key in reversed(keys)
                                          if key["pk"][5:] in matches]}}

    table = SimpleNamespace(name="catalog", query=query,
                            meta=SimpleNamespace(client=SimpleNamespace(batch_get_item=batch)))
    monkeypatch.setattr(shared_utils, "get_dynamodb_table", lambda: table)
    monkeypatch.setattr(shared_utils, "article_from_dynamodb", lambda item: SimpleNamespace(**item))
    monkeypatch.setattr(shared_utils, "get_popular_articles", lambda *args: pytest.fail("Read the global popularity index"))
    first = shared_utils.get_popular_articles_by_topics(ArticleListingQueryDTO(type="popular", topics=["python", "aws"], limit=2))
    assert [item.id for item in first] == ["c", "b"]
    assert first[0].offset is None
    second = shared_utils.get_popular_articles_by_topics(ArticleListingQueryDTO(
        type="popular", topics=["aws", "python"], limit=2, offset=first[-1].offset,
    ))
    assert [item.id for item in second] == ["a", "d"]
    assert all(item.offset is None for item in second)
    assert len(calls) == 3
    assert all(len(keys) <= 100 for keys in batches)
    assert all(sum(key["pk"] == "POST#a" for key in keys) <= 1 for keys in batches)
    for params in calls:
        expression = ConditionExpressionBuilder().build_expression(params["KeyConditionExpression"])
        assert set(expression.attribute_value_placeholders.values()) == {"POST_TAG_COMBO#aws#python"}
        assert params["Limit"] == 3
        assert params["IndexName"] == "TAG_COMBOS_BY_RATING"


@pytest.mark.parametrize("recover", [True, False])
def test_popular_topic_partition_retries_unprocessed_keys_without_partial_results(monkeypatch, recover):
    calls = []
    keys = [{"pk": "POST#matched", "sk": "META"}]
    candidate = article("matched", ["aws"], 10)

    def batch(**params):
        calls.append(params)
        if recover and len(calls) == 2:
            return {"Responses": {"catalog": [vars(candidate)]}}
        return {"Responses": {"catalog": []}, "UnprocessedKeys": {"catalog": {"Keys": keys}}}

    table = SimpleNamespace(
        name="catalog", query=lambda **params: {"Items": [
            {"post_id": "matched", "pk": "POST_TAG_COMBO#aws", "sk": "POST#123#matched",
             "tag_rating_sk": shared_utils.topic_rating_key(10, "matched")}]},
        meta=SimpleNamespace(client=SimpleNamespace(batch_get_item=batch)),
    )
    monkeypatch.setattr(shared_utils, "get_dynamodb_table", lambda: table)
    monkeypatch.setattr(shared_utils, "article_from_dynamodb", lambda item: SimpleNamespace(**item))
    if recover:
        results = shared_utils.get_popular_articles_by_topics(ArticleListingQueryDTO(type="popular", topics=["aws"]))
        assert [item.id for item in results] == ["matched"]
        assert len(calls) == 2
    else:
        with pytest.raises(RuntimeError, match="Unable to read all requested records"):
            shared_utils.get_popular_articles_by_topics(ArticleListingQueryDTO(type="popular", topics=["aws"]))
        assert len(calls) == 3
    assert all(call["RequestItems"]["catalog"]["Keys"] == keys for call in calls)


def test_sparse_popular_topic_query_loads_matching_metadata_only(monkeypatch):
    members = {f"item-{i}": article(f"item-{i}", ["rare"], 10_000 - i) for i in range(99, 10_000, 100)}
    loaded = {"global": 0, "topic": 0}

    def global_page(query, user):
        start = int(query.offset or 0)
        end = min(start + query.limit, 10_000)
        page = [article(f"item-{i}", ["rare"] if f"item-{i}" in members else ["other"], 10_000 - i)
                for i in range(start, end)]
        loaded["global"] += len(page)
        if end < 10_000:
            page[-1].offset = str(end)
        return page

    def batch(**kwargs):
        keys = kwargs["RequestItems"]["catalog"]["Keys"]
        loaded["topic"] += len(keys)
        return {"Responses": {"catalog": [vars(members[key["pk"].removeprefix("POST#")]) for key in keys]}}

    table = SimpleNamespace(name="catalog", query=lambda **kwargs: {
        "Items": [{"post_id": key, "pk": "POST_TAG_COMBO#rare", "sk": "POST#123#" + key,
                   "tag_rating_sk": shared_utils.topic_rating_key(members[key].rating, key)}
                  for key in list(members)[:kwargs["Limit"]]],
    }, meta=SimpleNamespace(client=SimpleNamespace(batch_get_item=batch)))
    monkeypatch.setattr(shared_utils, "get_popular_articles", global_page)
    monkeypatch.setattr(shared_utils, "get_dynamodb_table", lambda: table)
    monkeypatch.setattr(shared_utils, "article_from_dynamodb", lambda item: SimpleNamespace(**item))
    query = ArticleQueryDTO(type="popular", topics=["rare"], limit=40)
    previous = shared_utils.get_popular_articles_by_topics(query, or_mode=True)
    current = shared_utils.get_popular_articles_by_topics(query)
    assert [value.id for value in current] == [value.id for value in previous]
    assert loaded == {"global": 4000, "topic": 41}
    print(f"Sparse topic benchmark: {loaded['global']} global metadata records vs {loaded['topic']} matching records")


def test_public_cards_project_metadata_and_skip_deleting_owners(monkeypatch):
    calls = []

    def read(keys, *, consistent_read=True, projection):
        assert consistent_read
        calls.append(keys)
        if keys[0]['pk'].startswith('USER#'):
            return [{'pk': 'USER#a'}, {'pk': 'USER#b', 'deletion_id': 'pending'}]
        fields = set(projection['ExpressionAttributeNames'].values())
        assert {'id', 'status', 'preview', 'tags', 'user_slug', 'image_filename'} <= fields
        assert fields.isdisjoint({'content', 'source', 'generation'})
        return [{'id': key, 'user_id': key, 'title': key, 'post_slug': key, 'rating_sk': 0,
                 'created_at': 1, 'status': 'unpublished' if key == 'c' else 'published'}
                for key in ('c', 'b', 'a')]

    monkeypatch.setattr(shared_utils, 'batch_read_items', read)
    cards = shared_utils.get_public_article_cards(['a', 'b', 'c', 'a'])
    assert [card.id for card in cards] == ['a']
    assert len(calls[0]) == 3
    assert len(calls[1]) == 2

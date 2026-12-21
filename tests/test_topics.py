import os
import sys
from pathlib import Path

import pytest

project_root = Path(os.getenv("PROJECT_ROOT", Path(__file__).parents[1]))
sys.path.insert(0, str(project_root / "shared"))

previous_cwd = os.getcwd()
os.chdir(project_root / "shared")
import shared_utils
from query_dtos import TopicQueryDTO, TopicQueryType
os.chdir(previous_cwd)


def test_get_topics_delegates_latest_query(monkeypatch):
    query = TopicQueryDTO(type=TopicQueryType.LATEST, limit=6)
    expected = ["latest"]
    calls = []

    def get_latest_topics(query_dto, *, cards_only):
        assert not cards_only
        calls.append(query_dto)
        return expected

    monkeypatch.setattr(shared_utils, "get_latest_topics", get_latest_topics)

    assert shared_utils.get_topics(query) == expected
    assert calls == [query]


def test_topics_default_to_alphabetical_without_breaking_legacy_cursors(monkeypatch):
    monkeypatch.setattr(shared_utils, "get_topics_by_name", lambda query, *, cards_only: [query.type])
    assert shared_utils.get_topics() == [TopicQueryType.ALPHABETICAL]
    offset = shared_utils.encode_offset(
        {"pk": "POST_TAG#example", "sk": "META", "tag_type_pk": "POST_TAG", "created_at": 1}
    )
    assert TopicQueryDTO(offset=offset).type == TopicQueryType.LATEST
    with pytest.raises(ValueError, match="sort order"):
        TopicQueryDTO(type=TopicQueryType.ALPHABETICAL, offset=offset)


def test_get_topics_delegates_popular_query(monkeypatch):
    query = TopicQueryDTO(type=TopicQueryType.POPULAR, limit=4)
    expected = ["popular"]
    calls = []

    def get_popular_topics(query_dto, *, cards_only):
        assert not cards_only
        calls.append(query_dto)
        return expected

    monkeypatch.setattr(shared_utils, "get_popular_topics", get_popular_topics)

    assert shared_utils.get_topics(query) == expected
    assert calls == [query]


def test_get_popular_topics_queries_rating_index(monkeypatch):
    query = TopicQueryDTO(limit=4)
    calls = []

    def query_dynamodb_items(**kwargs):
        calls.append(kwargs)
        return ["popular"]

    monkeypatch.setattr(shared_utils, "query_dynamodb_items", query_dynamodb_items)

    assert shared_utils.get_popular_topics(query) == ["popular"]
    assert calls[0]["query_dto"] is query
    assert calls[0]["index_name"] == "TAGS_BY_TYPE_RATING"


@pytest.mark.parametrize("sort", list(TopicQueryType))
def test_topic_cards_only_read_display_fields(monkeypatch, sort):
    calls = []

    def query(**kwargs):
        calls.append(kwargs)
        return []

    monkeypatch.setattr(shared_utils, "query_dynamodb_items", query)
    shared_utils.get_topics(TopicQueryDTO(type=sort), cards_only=True)
    assert set(calls[0]["projection"]["ExpressionAttributeNames"].values()) == {
        "tag_name_sk", "name", "rating_sk", "posts_count", "image_filename", "description",
    }
    shared_utils.get_topics(TopicQueryDTO(type=sort))
    assert calls[1]["projection"] is None


def test_topic_directory_includes_topic_content():
    template_path = project_root / "web-lambda/templates/topics.html"
    shared_list = project_root / "shared/templates/fragments/topics.html"

    assert 'include "fragments/topics.html"' in template_path.read_text()
    assert 'include "fragments/topic.html"' in shared_list.read_text()


def test_topic_requests_keep_legacy_body_and_storage_fields_compatible():
    from article_dtos import UpdateArticleDTO
    from user_dtos import UpdateUserDTO
    from web import parse_dto

    assert parse_dto(UpdateArticleDTO, {"tags": ["café"]}).topics == ["café"]
    assert parse_dto(UpdateArticleDTO, {"tags": ["legacy"], "topics": ["current"]}).topics == ["current"]
    assert parse_dto(UpdateUserDTO, {"notify_tag_articles": False}).notify_topic_articles is False
    update = shared_utils.build_dynamodb_update_item_params(("POST#example", "META"), {"topics": ["café"]})
    assert "tags" in update["Update"]["ExpressionAttributeNames"].values()
    assert "topics" not in update["Update"]["ExpressionAttributeNames"].values()


def test_topic_fragment_propagates_pagination_offset():
    fragment = (project_root / "shared/templates/fragments/topic.html").read_text()

    assert 'data-offset="{{ topic.offset }}"' in fragment



@pytest.mark.parametrize(("fragment", "offset_expression"), [
    ("article.html", "article.offset"),
    ("user.html", "user.offset"),
    ("topic.html", "topic.offset"),
])
def test_paginated_fragments_propagate_offsets(fragment, offset_expression):
    source = (project_root / "shared/templates/fragments" / fragment).read_text()

    assert f'data-offset="{{{{ {offset_expression} }}}}"' in source

from web import read_json_body
"""API-only request dependencies.

The web lambda keeps the shared read/query dependencies in ``shared``;
upload and mutation request parsing belongs to the API lambda.
"""

from typing import Annotated

from article_dtos import UpdateArticleCommentDTO, UpdateArticleCommentImpressionDTO, UpdateArticleDTO, \
    UpdateArticleImpressionDTO, UpdateArticleStatusDTO, UpdateTopicDTO
from basic_dtos import ImageFileDTO
from cdn_cache_dtos import DropCDNCacheDTO
from category_dtos import UpdateCategoryDTO
from query_dtos import ArticleCommentQueryDTO
from related_articles import RelatedArticleQueryDTO
from redirect_dtos import UpsertRedirectDTO
from shared_utils import ArticleComment, ArticleCommentNotFoundError, get_article_comment
from topic_subscription_dtos import TopicSubscriptionDTO
from user_dtos import UpdateUserDTO, UpdateUserImpressionDTO, UpdateUserStatusDTO
from web import Depends, Body, HTTPException, Request, RequestValidationError


RelatedArticleQueryDep = Annotated[RelatedArticleQueryDTO, Depends()]


async def get_image_file(request: Request):
    form = await request.form()
    file = form.get("file")
    if file is None or not hasattr(file, "read"):
        raise HTTPException(status_code=422, detail="Missing file")
    try:
        return ImageFileDTO(content=await file.read(ImageFileDTO.MAX_IMAGE_SIZE + 1), filename=file.filename)
    except ValueError as exc:
        raise RequestValidationError({"file": str(exc)}) from exc


def get_update_user_dto(value: UpdateUserDTO = Body(...)) -> UpdateUserDTO:
    return value


def get_topic_subscription_dto(value: TopicSubscriptionDTO = Body(...)) -> TopicSubscriptionDTO:
    return value


def get_drop_cdn_cache_dto(value: DropCDNCacheDTO = Body(...)) -> DropCDNCacheDTO:
    return value


def get_upsert_redirect_dto(value: UpsertRedirectDTO = Body(...)) -> UpsertRedirectDTO:
    return value


def get_update_user_status_dto(value: UpdateUserStatusDTO = Body(...)) -> UpdateUserStatusDTO:
    return value


def get_update_article_dto(value: UpdateArticleDTO = Body(...)) -> UpdateArticleDTO:
    return value


def get_update_article_status_dto(value: UpdateArticleStatusDTO = Body(...)) -> UpdateArticleStatusDTO:
    return value


def get_update_article_impression_dto(value: UpdateArticleImpressionDTO = Body(...)) -> UpdateArticleImpressionDTO:
    return value


def get_article_comment_by_id(article_id: str, comment_id: str) -> ArticleComment:
    try:
        return get_article_comment(article_id, comment_id)
    except ArticleCommentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


def get_update_article_comment_dto(value: UpdateArticleCommentDTO = Body(...)) -> UpdateArticleCommentDTO:
    return value


def get_update_article_comment_impression_dto(
        value: UpdateArticleCommentImpressionDTO = Body(...)) -> UpdateArticleCommentImpressionDTO:
    return value


def get_update_user_impression_dto(value: UpdateUserImpressionDTO = Body(...)) -> UpdateUserImpressionDTO:
    return value


def get_update_topic_dto(value: UpdateTopicDTO = Body(...)) -> UpdateTopicDTO:
    return value


def get_update_category_dto(value: UpdateCategoryDTO = Body(...)) -> UpdateCategoryDTO:
    return value


UpdateUserDTODep = Annotated[UpdateUserDTO, Depends(get_update_user_dto)]
UpdateUserStatusDTODep = Annotated[UpdateUserStatusDTO, Depends(get_update_user_status_dto)]
UpdateArticleDTODep = Annotated[UpdateArticleDTO, Depends(get_update_article_dto)]
UpdateArticleStatusDTODep = Annotated[UpdateArticleStatusDTO, Depends(get_update_article_status_dto)]
UpdateArticleImpressionDTODep = Annotated[UpdateArticleImpressionDTO, Depends(get_update_article_impression_dto)]
ArticleCommentDep = Annotated[ArticleComment, Depends(get_article_comment_by_id)]
UpdateArticleCommentDTODep = Annotated[UpdateArticleCommentDTO, Depends(get_update_article_comment_dto)]
UpdateArticleCommentImpressionDTODep = Annotated[
    UpdateArticleCommentImpressionDTO, Depends(get_update_article_comment_impression_dto)]
UpdateTopicDTODep = Annotated[UpdateTopicDTO, Depends(get_update_topic_dto)]
UpdateCategoryDTODep = Annotated[UpdateCategoryDTO, Depends(get_update_category_dto)]
TopicSubscriptionDTODep = Annotated[TopicSubscriptionDTO, Depends(get_topic_subscription_dto)]
DropCDNCacheDTODep = Annotated[DropCDNCacheDTO, Depends(get_drop_cdn_cache_dto)]
UpsertRedirectDTODep = Annotated[UpsertRedirectDTO, Depends(get_upsert_redirect_dto)]
ImageFileDTODep = Annotated[ImageFileDTO, Depends(get_image_file)]
UpdateUserImpressionDTODep = Annotated[UpdateUserImpressionDTO, Depends(get_update_user_impression_dto)]

ArticleCommentQueryDep = Annotated[ArticleCommentQueryDTO, Depends()]


async def get_share_payload(request: Request):
    if len(await request.body()) > 4096:
        raise HTTPException(413, 'Sharing event too large')
    try:
        return await read_json_body(request)
    except ValueError:
        raise HTTPException(422, 'Invalid sharing event') from None


SharePayloadDep = Annotated[dict, Depends(get_share_payload)]

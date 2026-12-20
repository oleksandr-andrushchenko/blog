from typing import Annotated, Optional

from thread_utils import to_thread

from query_dtos import ArticleListingQueryDTO, ArticleQueryDTO, BaseQueryDTO, CategoryQueryDTO, decode_query_offset
from shared_utils import (
    User,
    Article,
    TopicQueryDTO,
    UserQueryDTO,
    InvalidTokenError,
    ArticleNotFoundError,
    UserNotFoundError,
    get_user_by_auth_token,
    get_article,
    get_user,
    Topic,
    TopicNotFoundError,
    get_topic,
    Category,
    CategoryNotFoundError,
    get_category,
)
from web import (
    Depends,
    HTTPException,
    Query,
    Request,
    parse_dto,
    RequestValidationError,
)


def validate_collection_offset(query: BaseQueryDTO, key: str, partition: str) -> None:
    if query.offset is None:
        return
    try:
        if decode_query_offset(query.offset).get(key) != partition:
            raise ValueError("offset does not match this collection")
    except ValueError as exc:
        raise RequestValidationError({"offset": str(exc)}) from exc


def _resolve_user(request: Request) -> User | None:
    token = request.cookies.get("token")
    if not token:
        return None

    try:
        return get_user_by_auth_token(token)
    except InvalidTokenError:
        return None


def get_cur_user(request: Request) -> User:
    user = get_opt_cur_user(request)
    if not user:
        raise HTTPException(status_code=401)

    return user


def get_opt_cur_user(request: Request) -> User | None:
    if not hasattr(request.state, "cur_user"):
        request.state.cur_user = _resolve_user(request)
    return request.state.cur_user


CurUserDep = Annotated[User, Depends(get_cur_user)]
OptCurUserDep = Annotated[Optional[User], Depends(get_opt_cur_user)]


async def get_article_by_id(article_id: str, cur_user: OptCurUserDep = None) -> Article:
    try:
        return await to_thread(get_article, article_id, cur_user)
    except ArticleNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))


async def get_topic_by_slug(slug: str, cur_user: CurUserDep) -> Topic:
    try:
        return await to_thread(get_topic, slug, cur_user)
    except TopicNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))


async def get_user_by_id(user_id: str, cur_user: OptCurUserDep = None) -> User:
    try:
        return await to_thread(get_user, user_id, cur_user)
    except UserNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))


async def get_category_by_slug(slug: str) -> Category:
    try:
        return await to_thread(get_category, slug)
    except CategoryNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))


def get_article_query(request: Request, topics: list[str] = Query([])) -> ArticleQueryDTO:
    data = dict(request.query_params)
    data.update({"topics": topics if "topics" in request.query_params else request.query_params.getlist("tags")})
    return parse_dto(ArticleQueryDTO, data)


def get_article_listing_query(request: Request, topics: list[str] = Query([])) -> ArticleListingQueryDTO:
    data = dict(request.query_params)
    data.update({"topics": topics if "topics" in request.query_params else request.query_params.getlist("tags")})
    return parse_dto(ArticleListingQueryDTO, data)


UserDep = Annotated[User, Depends(get_user_by_id)]
UserQueryDep = Annotated[UserQueryDTO, Depends()]
ArticleDep = Annotated[Article, Depends(get_article_by_id)]
ArticleQueryDep = Annotated[ArticleQueryDTO, Depends(get_article_query)]
ArticleListingQueryDep = Annotated[ArticleListingQueryDTO, Depends(get_article_listing_query)]
TopicQueryDep = Annotated[TopicQueryDTO, Depends()]
TopicDep = Annotated[Topic, Depends(get_topic_by_slug)]
CategoryDep = Annotated[Category, Depends(get_category_by_slug)]
CategoryQueryDep = Annotated[CategoryQueryDTO, Depends()]

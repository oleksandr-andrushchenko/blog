from http import HTTPStatus
from typing import Annotated

from thread_utils import to_thread

from starlette.responses import HTMLResponse

from page_metadata import get_error_page_metadata
from shared_deps import OptCurUserDep
from query_dtos import ArticleListingQueryDTO, UserQueryDTO, UserQueryType
from shared_utils import Article, User, ArticleNotFoundError, UserNotFoundError, get_html_content
from web import Depends, HTTPException, Request, parse_dto
from web_utils import (
    get_article_by_slugs, get_user_by_slug, parse_articles_url_slugs_path,
)


def get_error_response(status_code: int, details: dict | str = None, request: Request | None = None):
    status_enum = HTTPStatus(status_code)
    public_data = {
        "code": status_code,
        "title": status_enum.phrase,
        "message": status_enum.description,
        "details": details,
    }

    content = get_html_content("error.html", {
        **public_data,
        "page_metadata": get_error_page_metadata(status_enum),
        **({"request": request} if request is not None else {}),
    })

    return HTMLResponse(
        status_code=status_code,
        content=content
    )


def get_user_query_by_slugs(request: Request, type: str) -> UserQueryDTO:
    try:
        query_type = UserQueryType(type)
    except ValueError:
        raise HTTPException(status_code=404) from None
    data = dict(request.query_params)
    data.update({"type": query_type})
    return parse_dto(UserQueryDTO, data)



def get_article_query_by_slugs(request: Request, slugs_path: str) -> ArticleListingQueryDTO:
    data = dict(request.query_params)
    data.update(parse_articles_url_slugs_path(slugs_path))
    return parse_dto(ArticleListingQueryDTO, data)



async def _get_user_by_slug(slug: str, cur_user: OptCurUserDep = None) -> User:
    try:
        return await to_thread(get_user_by_slug, slug, cur_user)
    except UserNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))



async def _get_article_by_slugs(user_slug: str, article_slug: str, cur_user: OptCurUserDep = None) -> Article:
    try:
        return await to_thread(get_article_by_slugs, user_slug, article_slug, cur_user)
    except ArticleNotFoundError as e:
        raise HTTPException(
            status_code=404,
            detail=str(e),
        )
    except UserNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))



UserBySlugDep = Annotated[User, Depends(_get_user_by_slug)]
UserQueryBySlugsDep = Annotated[UserQueryDTO, Depends(get_user_query_by_slugs)]
ArticleBySlugsDep = Annotated[Article, Depends(_get_article_by_slugs)]
ArticleQueryBySlugsDep = Annotated[ArticleListingQueryDTO, Depends(get_article_query_by_slugs)]

import inspect
import json
import re
from dataclasses import asdict, fields, is_dataclass
from decimal import Decimal
from enum import Enum
from functools import cached_property
from typing import Annotated, get_args, get_origin, get_type_hints
from urllib.parse import quote

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Match, Route
from topic_compat import TOPIC_STORAGE_NAMES


def register_legacy_routes(app):
    def alias(path, destination, methods=("GET",)):
        async def redirect(request):
            target = quote(destination.format(**request.path_params), safe="/:@-._~!$&'()*+,;=")
            if request.url.query:
                target += "?" + request.url.query
            return RedirectResponse(target, status_code=308)

        app.router.routes.append(Route(path, redirect, methods=methods, name=f"legacy-{path}"))

    for old, current in (("/post-tags", "/topics"), ("/tags", "/topics"),
                         ("/tags-fragment", "/topics-fragment"), ("/tag-subscriptions", "/topic-subscriptions")):
        methods = ("GET", "POST", "PATCH", "DELETE", "PUT")
        alias(old, current, methods)
        alias(old + "/{rest:path}", current + "/{rest}", methods)
    alias("/posts-fragment", "/articles-fragment")
    alias("/users/{user_id}/posts-fragment", "/users/{user_id}/articles-fragment")


class TrailingSlashMiddleware(BaseHTTPMiddleware):
    """Remove trailing slashes only when the target route supports the method."""

    async def dispatch(self, request, call_next):
        path = request.scope["path"]
        target_path = path.rstrip("/") or "/"
        strip_slash = False
        if path != target_path:
            target_scope = {**request.scope, "path": target_path}
            strip_slash = any(route.matches(target_scope)[0] == Match.FULL
                              for route in request.app.routes)

        if strip_slash:
            raw_path = request.scope.get("raw_path", quote(path, safe="/@").encode()).decode("ascii")
            raw_path = re.sub(r"(?:/|%2[fF])+$", "", raw_path) or "/"
            # A relative Location beginning with // would redirect to another host.
            if raw_path.startswith("//"):
                raw_path = "/%2F" + raw_path[2:]
            target = raw_path
            query = request.scope.get("query_string", b"").decode("ascii")
            if query:
                target += "?" + query
            return RedirectResponse(target, status_code=308)
        return await call_next(request)


class RequestValidationError(ValueError):
    def __init__(self, details):
        self.details = details
        super().__init__(str(details))


def parse_dto(dto_type, data):
    if not isinstance(data, dict):
        raise RequestValidationError({"body": "Expected a JSON object"})
    try:
        allowed = {field.name for field in fields(dto_type) if field.init}
        fields_from_request = {k: v for k, v in data.items() if k in allowed}
        for canonical, legacy in TOPIC_STORAGE_NAMES.items():
            if canonical in allowed and canonical not in fields_from_request and legacy in data:
                fields_from_request[canonical] = data[legacy]
        return dto_type(**fields_from_request)
    except (TypeError, ValueError) as exc:
        message = str(exc)
        field = message.split(" ", 1)[0] if message else "request"
        raise RequestValidationError({field: message}) from exc


def jsonable(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if is_dataclass(value):
        return {key: jsonable(item) for key, item in asdict(value).items()}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, list):
        return [jsonable(item) for item in value]
    if isinstance(value, dict):
        return {key: jsonable(item) for key, item in value.items()}
    return value


def json_response(value, status_code=200):
    return JSONResponse(jsonable(value), status_code=status_code)


class Depends:
    def __init__(self, dependency=None): self.dependency = dependency


class Query:
    def __init__(self, default=None): self.default = default


class Body(Query):
    pass


async def read_json_body(request):
    """Parse client JSON without treating malformed input as a server failure."""
    raw = await request.body()
    diagnostics = {"body_bytes": len(raw)}
    request.scope["json_body_diagnostics"] = diagnostics
    try:
        body = await request.json()
    except json.JSONDecodeError as exc:
        diagnostics.update(body_error="empty_body" if not raw.strip() else "invalid_json",
                           json_line=exc.lineno, json_column=exc.colno, json_position=exc.pos)
        raise RequestValidationError({"body": "Expected a valid JSON object"}) from exc
    except UnicodeDecodeError as exc:
        diagnostics["body_error"] = "invalid_encoding"
        raise RequestValidationError({"body": "Expected a valid JSON object"}) from exc
    if not isinstance(body, dict):
        diagnostics["body_error"] = "expected_object"
        raise RequestValidationError({"body": "Expected a JSON object"})
    return body


async def resolve(function, request):
    hints = get_type_hints(function, include_extras=True)
    values = {}
    body = None
    for name, parameter in inspect.signature(function).parameters.items():
        annotation = hints.get(name, parameter.annotation)
        metadata = get_args(annotation)[1:] if get_origin(annotation) is Annotated else ()
        dependency = next((item for item in metadata if isinstance(item, Depends)), None)
        if dependency:
            values[name] = await resolve(dependency.dependency or get_args(annotation)[0], request)
        elif annotation is Request:
            values[name] = request
        elif name in request.path_params:
            values[name] = request.path_params[name]
        elif inspect.isclass(annotation) and is_dataclass(annotation):
            body = await read_json_body(request) if body is None else body
            values[name] = parse_dto(annotation, body)
        else:
            default = parameter.default.default if isinstance(parameter.default, Query) else parameter.default
            if default is inspect.Parameter.empty: default = None
            values[name] = request.query_params.getlist(name) if get_origin(
                annotation) is list else request.query_params.get(name, default)
    if inspect.isclass(function) and is_dataclass(function):
        return parse_dto(function, values)
    result = function(**values)
    return await result if inspect.isawaitable(result) else result


class Application(Starlette):
    def __init__(self, *, request_policy=None, **kwargs):
        super().__init__(**kwargs)
        self.request_policy = request_policy
        self.router.redirect_slashes = False
        self.url_routes = []

    @cached_property
    def routes_by_name(self):
        # Match the router's first registered handler before URL-only metadata.
        routes = {}
        for route in (*self.routes, *self.url_routes):
            routes.setdefault(route.name, route)
        return routes

    def add_url_route(self, path, name):
        """Register route metadata for URL generation without a request handler."""
        self.url_routes.append(Route(path, lambda request: Response(status_code=404), name=name))
        self.__dict__.pop("routes_by_name", None)

    def middleware(self, middleware_type):
        def register(function):
            self.add_middleware(BaseHTTPMiddleware, dispatch=function)
            return function

        return register

    def exception_handler(self, exception_type):
        def register(function):
            self.exception_handlers[exception_type] = function
            return function

        return register

    def _route(self, path, methods, name, response_class, status_code, middleware=None):
        def register(endpoint):
            async def dispatch(request):
                request.scope["route_name"] = name
                if self.request_policy is not None:
                    await self.request_policy(request, name)
                result = await resolve(endpoint, request)
                if isinstance(result, Response): return result
                if status_code == 204: return Response(status_code=204)
                if response_class is HTMLResponse: return HTMLResponse(result, status_code=status_code)
                return json_response(result, status_code)

            self.router.routes.append(Route(path, dispatch, methods=methods, name=name, middleware=middleware))
            self.__dict__.pop("routes_by_name", None)
            return endpoint

        return register

    def get(self, path, *, name=None, response_class=None, status_code=200, middleware=None):
        return self._route(path, ["GET"], name, response_class, status_code, middleware)

    def post(self, path, *, name=None, response_class=None, status_code=200):
        return self._route(path, ["POST"], name, response_class, status_code)

    def patch(self, path, *, name=None, response_class=None, status_code=200):
        return self._route(path, ["PATCH"], name, response_class, status_code)

    def delete(self, path, *, name=None, response_class=None, status_code=200):
        return self._route(path, ["DELETE"], name, response_class, status_code)

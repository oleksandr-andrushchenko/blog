"""Exercise both Lambdas' registered exception handlers through ASGI routing."""
import asyncio
import base64
from dataclasses import dataclass
from contextlib import nullcontext
import importlib.util
import json
import logging
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

project_root = Path(os.environ.get("PROJECT_ROOT", Path(__file__).resolve().parents[1]))
for directory in ("shared", "api-lambda", "web-lambda"):
    sys.path.insert(0, str(project_root / directory))

from jinja2 import DictLoader, Environment
from lambda_adapter import make_handler
from starlette.exceptions import HTTPException
from app_config import config as app_config
from web import Application, Request, Response
import shared_utils
from shared_utils import Redirect


@dataclass
class ExampleBody:
    message: str


class ExceptionHandlerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.modules = []
        with patch.dict(app_config, {"telegram_log_level": "OFF"}):
            for service in ("api", "web"):
                spec = importlib.util.spec_from_file_location(
                    f"{service}_app_exception_tests", project_root / f"{service}-lambda/app.py")
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                cls.modules.append(module)

    def test_article_routes_reject_wrong_sort_cursor_before_loading_articles(self):
        offset = shared_utils.encode_offset({
            "pk": "POST#ea1c0fa7-075f-45e2-aa46-4df4540c8886", "sk": "META",
            "post_status_pk": "POST#published", "rating_sk": 11788053264236,
        })
        for module in self.modules:
            paths = ("/articles", "/web-protocols/articles") if module.__name__.startswith("web_") \
                else ("/articles-fragment",)
            for path in paths:
                with self.subTest(module=module.__name__, path=path):
                    with patch.dict(app_config, {
                        "function_templates_dir": str(project_root / "web-lambda/templates"),
                    }):
                        templates = shared_utils.get_jinja2_env()
                    with patch.object(shared_utils, "jinja2_env", return_value=templates), \
                            patch.object(module, "get_articles") as get_articles, \
                            patch.object(module, "logger") as logger:
                        response = make_handler(module.app)({
                            "rawPath": path, "rawQueryString": urlencode({"offset": offset}),
                            "headers": {"host": "example.com"},
                            "requestContext": {"http": {"method": "GET"}},
                        }, None)
                    if module.__name__.startswith("web_"):
                        self.assertEqual(response["statusCode"], 308)
                        self.assertTrue(response["headers"]["location"].endswith(path))
                    else:
                        self.assertEqual(response["statusCode"], 422)
                        self.assertIn("offset", response["body"])
                    get_articles.assert_not_called()
                    logger.error.assert_not_called()

    def invoke(self, module, exception, path="/failure", status=200, redirect=None):
        app = Application()
        app.exception_handlers.update(module.app.exception_handlers)
        app.middleware("http")(module.access_log_middleware)
        if hasattr(module, "inject_template_global_vars"):
            app.middleware("http")(module.inject_template_global_vars)
        app.url_routes = [*module.app.routes, *module.app.url_routes]

        @app.get("/failure", name="failure")
        async def failure():
            if exception is not None:
                raise exception
            return Response(status_code=status)

        async def run():
            messages = []

            request_sent = False

            async def receive():
                nonlocal request_sent
                if request_sent:
                    await asyncio.Event().wait()
                request_sent = True
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                messages.append(message)

            scope = {"type": "http", "method": "GET", "path": path,
                     "root_path": "", "query_string": b"token=private-query", "scheme": "http",
                     "server": ("testserver", 80),
                     "client": ("192.0.2.10", 12345),
                     "headers": [(b"content-type", b"application/json"),
                                 (b"host", b"example.execute-api.amazonaws.com"),
                                 (b"user-agent", b"ExampleBrowser/1.0"),
                                 (b"authorization", b"Bearer private-token"),
                                 (b"x-forwarded-for", b"spoofed-ip")],
                     "aws_request_id": "request-123"}
            # The harness includes only access logging middleware; supply the renderer with
            # the template paths and request context normally set by the web app.
            with patch.dict(app_config, {
                "function_templates_dir": str(project_root / "web-lambda/templates"),
            }):
                templates = shared_utils.get_jinja2_env()
            templates.globals["request"] = Request(scope)
            redirect_lookup = patch.object(module, "find_redirect", return_value=redirect) \
                if hasattr(module, "find_redirect") else nullcontext()
            with patch.object(shared_utils, "jinja2_env", return_value=templates), redirect_lookup:
                try:
                    await app(scope, receive, send)
                except Exception as raised:
                    # Starlette re-raises unhandled errors after sending the response.
                    self.assertIs(raised, exception)
            return messages

        return asyncio.run(run())

    def test_web_404_redirects_matching_paths_permanently(self):
        module = next(module for module in self.modules if module.__name__.startswith("web_"))
        redirect = Redirect(path="/old-page", redirect_to="/articles?source=legacy#overview")

        messages = self.invoke(module, None, path="/old-page", redirect=redirect)

        self.assertEqual(messages[0]["status"], 308)
        self.assertEqual(dict(messages[0]["headers"])[b"location"],
                         b"/articles?source=legacy&token=private-query#overview")

    def test_web_404_does_not_look_up_redirects_for_files(self):
        module = next(module for module in self.modules if module.__name__.startswith("web_"))
        redirect = Redirect(path="/missing.css", redirect_to="/styles.css")

        messages = self.invoke(module, None, path="/missing.css", redirect=redirect)

        self.assertEqual(messages[0]["status"], 404)
        self.assertNotIn(b"location", dict(messages[0]["headers"]))

    def assert_response_format(self, module, messages, status):
        headers = dict(messages[0]["headers"])
        body = b"".join(message.get("body", b"") for message in messages)
        if module.__name__.startswith("api_"):
            self.assertEqual(headers[b"content-type"], b"application/json")
            self.assertEqual(json.loads(body)["code"], status)
        else:
            self.assertTrue(headers[b"content-type"].startswith(b"text/html"))
            self.assertIn(f"<h1>{status} - ".encode(), body)
            self.assertIn(b"Back home", body)

    def test_http_exceptions_log_access_once_at_status_level(self):
        for module in self.modules:
            for status in (400, 404, 500, 503):
                with self.subTest(module=module.__name__, status=status), patch.object(module, "logger") as logger:
                    messages = self.invoke(module, HTTPException(status, "detail"))
                    self.assertEqual(messages[0]["status"], status)
                    self.assert_response_format(module, messages, status)
                    logger.log.assert_called_once()
                    logger.error.assert_not_called()
                    level, access_log = logger.log.call_args.args
                    self.assertEqual(level, logging.DEBUG if status == 404 else logging.WARNING if status < 500 else logging.ERROR)
                    self.assertIn(f'HTTP/1.1" {status} ', access_log)
                    self.assertEqual(len(logger.mock_calls), 1)

    def test_unhandled_exception_logs_access_and_traceback_and_hides_details(self):
        for module in self.modules:
            with self.subTest(module=module.__name__), patch.object(module, "logger") as logger:
                exc = ValueError("private failure details")
                messages = self.invoke(module, exc)
                self.assertEqual(messages[0]["status"], 500)
                self.assert_response_format(module, messages, 500)
                body = b"".join(message.get("body", b"") for message in messages)
                self.assertNotIn(b"private failure details", body)
                logger.error.assert_called_once()
                logger.log.assert_called_once()
                self.assertEqual(len(logger.mock_calls), 2)
                level, access_log = logger.log.call_args.args
                self.assertEqual(level, logging.ERROR)
                self.assertIn('HTTP/1.1" 500 ', access_log)
                self.assertEqual(logger.error.call_args.args, ("Unhandled request exception",))
                self.assertIs(logger.error.call_args.kwargs["exc_info"], exc)

    def test_missing_endpoint_includes_request_context(self):
        for module in self.modules:
            with self.subTest(module=module.__name__), patch.object(module, "logger") as logger:
                messages = self.invoke(module, None, path="/missing-endpoint")
                self.assertEqual(messages[0]["status"], 404)
                logger.log.assert_called_once()
                logger.error.assert_not_called()
                level, access_log = logger.log.call_args.args
                self.assertEqual(level, logging.DEBUG)
                self.assertRegex(access_log, r'^192\.0\.2\.10 - ')
                self.assertIn(
                    '"GET http://example.execute-api.amazonaws.com/missing-endpoint?token=private-query HTTP/1.1" '
                    '404 - "-" "ExampleBrowser/1.0"', access_log)
                self.assertNotIn("private-token", access_log)
                self.assertNotIn("spoofed", access_log)

    def test_success_and_redirect_responses_log_access_at_status_level(self):
        for module in self.modules:
            for status in (200, 204, 301, 308):
                with self.subTest(module=module.__name__, status=status), patch.object(module, "logger") as logger:
                    messages = self.invoke(module, None, status=status)
                    self.assertEqual(messages[0]["status"], status)
                    logger.log.assert_called_once()
                    logger.error.assert_not_called()
                    level, access_log = logger.log.call_args.args
                    self.assertEqual(level, logging.DEBUG if status < 400 else logging.INFO)
                    self.assertIn(f'HTTP/1.1" {status} ', access_log)
                    self.assertEqual(len(logger.mock_calls), 1)

    def test_web_legacy_static_files_redirect_to_static_domain(self):
        module = next(module for module in self.modules if module.__name__.startswith("web_"))

        async def invoke(path, query_string=b""):
            request = Request({
                "type": "http", "method": "GET", "path": path, "root_path": "",
                "query_string": query_string, "scheme": "https", "server": ("example.com", 443),
                "client": ("192.0.2.10", 12345), "headers": [(b"host", b"example.com")],
            })

            async def call_next(_request):
                return Response("OK")

            return await module.redirect_legacy_static_files(request, call_next)

        with patch.object(module, "get_static_base_url", return_value="https://static.example.com"):
            response = asyncio.run(invoke("/styles.css", b"_=42"))
            self.assertEqual(response.status_code, 308)
            self.assertEqual(response.headers["location"], "https://static.example.com/styles.css?_=42")
            self.assertEqual(asyncio.run(invoke("/robots.txt")).status_code, 200)
            self.assertEqual(asyncio.run(invoke("/ads.txt")).status_code, 200)
            sitemap = asyncio.run(invoke("/sitemap.xml"))
            self.assertEqual(sitemap.status_code, 308)
            self.assertEqual(sitemap.headers["location"], "https://static.example.com/sitemap.xml")

    def test_ads_txt_requires_a_valid_production_publisher(self):
        module = next(module for module in self.modules if module.__name__.startswith("web_"))
        settings = {"google_adsense_id": "ca-pub-1234567890123456"}
        with patch.object(module, "get_config", return_value=settings), patch.object(module, "is_prod") as prod:
            prod.return_value = False
            self.assertEqual(asyncio.run(module.ads_txt()).status_code, 404)
            prod.return_value = True
            response = asyncio.run(module.ads_txt())
            self.assertEqual(response.body, b"google.com, pub-1234567890123456, DIRECT, f08c47fec0942fa0\n")
            for invalid in (None, "pub-1234567890123456", "ca-pub-123", "ca-pub-123456789012345６"):
                settings["google_adsense_id"] = invalid
                self.assertEqual(asyncio.run(module.ads_txt()).status_code, 404)

    def test_web_robots_and_sitemap_are_served_for_the_main_domain(self):
        module = next(module for module in self.modules if module.__name__.startswith("web_"))
        request = Request({
            "type": "http", "method": "GET", "path": "/robots.txt", "root_path": "",
            "query_string": b"", "scheme": "https", "server": ("example.com", 443),
            "client": ("192.0.2.10", 12345), "headers": [(b"host", b"example.com")],
            "app": module.app,
        })

        with patch.object(shared_utils, "get_static_base_url", return_value="https://static.example.com"):
            robots = asyncio.run(module.robots_txt(request))
            sitemap = asyncio.run(module.sitemap_xml(request))
        self.assertIn(b"Allow: /", robots.body)
        self.assertIn(b"Sitemap: https://static.example.com/sitemap.xml", robots.body)
        self.assertEqual(sitemap.status_code, 301)
        self.assertEqual(sitemap.headers["location"], "https://static.example.com/sitemap.xml")

    def test_concurrent_renders_keep_each_request_and_restore_context(self):
        env = Environment(loader=DictLoader({"page.html": "{{ request.url.path }}"}))

        def request(path):
            return Request({"type": "http", "method": "GET", "path": path,
                            "root_path": "", "scheme": "https", "query_string": b"",
                            "server": ("example.com", 443), "headers": []})

        for module in self.modules:
            with self.subTest(module=module.__name__):
                async def run():
                    outer_request = request("/outer")
                    token = shared_utils.template_request.set(outer_request)
                    ready = asyncio.Event()
                    started = 0

                    async def render_next(_request):
                        nonlocal started
                        started += 1
                        if started == 2:
                            ready.set()
                        await ready.wait()
                        return shared_utils.get_html_content("page.html")

                    async def render(path):
                        result = await module.inject_template_global_vars(request(path), render_next)
                        self.assertIs(shared_utils.template_request.get(), outer_request)
                        return result

                    try:
                        return await asyncio.gather(render("/articles"), render("/users"))
                    finally:
                        shared_utils.template_request.reset(token)

                with patch.object(shared_utils, "jinja2_env", return_value=env):
                    self.assertEqual(asyncio.run(run()), ["/articles", "/users"])
                self.assertIsNone(shared_utils.template_request.get())
                self.assertNotIn("request", env.globals)

    def test_lambda_returns_rendered_error_response_after_starlette_reraises(self):
        for module in self.modules:
            with self.subTest(module=module.__name__), patch.object(module, "logger") as logger:
                app = Application()
                app.exception_handlers.update(module.app.exception_handlers)
                app.middleware("http")(module.inject_template_global_vars)
                app.middleware("http")(module.access_log_middleware)
                app.url_routes = [*module.app.routes, *module.app.url_routes]

                @app.get("/failure", name="failure")
                async def failure():
                    raise ValueError("private failure details")

                with patch.dict(app_config, {
                    "function_templates_dir": str(project_root / "web-lambda/templates"),
                }):
                    templates = shared_utils.get_jinja2_env()
                with patch.object(shared_utils, "jinja2_env", return_value=templates):
                    response = make_handler(app)({
                        "rawPath": "/failure", "headers": {"host": "example.com"},
                        "requestContext": {"http": {"method": "GET"}},
                    }, None)

                self.assertEqual(response["statusCode"], 500)
                body = response["body"]
                if module.__name__.startswith("web_"):
                    self.assertTrue(response["headers"]["content-type"].startswith("text/html"))
                    self.assertIn("<h1>500 - Internal Server Error</h1>", body)
                    self.assertIn("Back home", body)
                else:
                    self.assertEqual(response["headers"]["content-type"], "application/json")
                    self.assertEqual(json.loads(body)["code"], 500)
                self.assertNotIn("private failure details", body)
                logger.error.assert_called_once()
                logger.log.assert_called_once()

    def test_explicit_render_request_overrides_ambient_context(self):
        env = Environment(loader=DictLoader({"page.html": "{{ request }}"}))
        token = shared_utils.template_request.set("ambient")
        try:
            with patch.object(shared_utils, "jinja2_env", return_value=env):
                self.assertEqual(shared_utils.get_html_content("page.html"), "ambient")
                self.assertEqual(shared_utils.get_html_content("page.html", {"request": "explicit"}), "explicit")
        finally:
            shared_utils.template_request.reset(token)
        self.assertNotIn("request", env.globals)

    def test_invalid_json_is_a_client_error_with_safe_access_log_context(self):
        cases = [
            (b"", "application/json", "empty_body"),
            (b" \n", "application/json", "empty_body"),
            (b"name=Private+Reporter&message=private-content", "application/x-www-form-urlencoded", "invalid_json"),
            (b'{"message": "private-content",}', "application/json", "invalid_json"),
            (b'\xff', "application/json", "invalid_encoding"),
            (b"null", "application/json", "expected_object"),
            (b"[]", "application/json", "expected_object"),
            (b'"private-content"', "application/json", "expected_object"),
        ]
        for module in self.modules:
            for raw, content_type, reason in cases:
                with self.subTest(module=module.__name__, raw=raw), patch.object(module, "logger") as logger:
                    app = Application()
                    app.exception_handlers.update(module.app.exception_handlers)
                    app.middleware("http")(module.access_log_middleware)
                    app.url_routes = [*module.app.routes, *module.app.url_routes]

                    @app.post("/report", name="example-report")
                    async def report(body: ExampleBody):
                        self.fail("Invalid request reached the report handler")

                    with patch.dict(app_config, {"function_templates_dir": str(project_root / "web-lambda/templates")}):
                        templates = shared_utils.get_jinja2_env()
                    with patch.object(shared_utils, "jinja2_env", return_value=templates):
                        response = make_handler(app)({
                            "rawPath": "/report", "body": base64.b64encode(raw).decode(), "isBase64Encoded": True,
                            "headers": {"host": "example.com", "content-type": content_type,
                                        "content-length": str(len(raw)), "authorization": "Bearer private-token",
                                        "cookie": "session=private-cookie"},
                            "requestContext": {"http": {"method": "POST"}},
                        }, type("Context", (), {"aws_request_id": "request-json-123"})())
                    self.assertEqual(response["statusCode"], 422, response)
                    logger.error.assert_not_called()
                    logger.log.assert_called_once()
                    self.assertEqual(logger.log.call_args.args[0], logging.WARNING)
                    context = logger.log.call_args.kwargs["extra"]["context"]
                    self.assertEqual(context["body_error"], reason)
                    self.assertEqual(context["body_bytes"], len(raw))
                    self.assertEqual(context["content_type"], content_type)
                    self.assertEqual(context["content_length"], str(len(raw)))
                    self.assertEqual(context["route_name"], "example-report")
                    self.assertEqual(context["aws_request_id"], "request-json-123")
                    if reason in {"empty_body", "invalid_json"}:
                        self.assertIn("json_position", context)
                    self.assertNotIn("private-", json.dumps(context))
                    self.assertNotIn("Private+Reporter", json.dumps(context))

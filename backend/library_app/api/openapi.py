"""Generate an OpenAPI document from the registered Flask routes."""

import re


CONVERTER = re.compile(r"<(?:(?P<converter>[^:>]+):)?(?P<name>[^>]+)>")


def _openapi_path(rule):
    return CONVERTER.sub(lambda match: "{" + match.group("name") + "}", rule)


def build_openapi(app):
    paths = {}
    for rule in sorted(app.url_map.iter_rules(), key=lambda item: item.rule):
        if rule.endpoint == "static":
            continue
        path = _openapi_path(rule.rule)
        item = paths.setdefault(path, {})
        for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            operation_id = f"{rule.endpoint.replace('.', '_')}_{method.lower()}"
            item[method.lower()] = {
                "operationId": operation_id,
                "summary": rule.endpoint.replace(".", " ").replace("_", " ").title(),
                "responses": {"200": {"description": "Successful response"}, "400": {"description": "Invalid request"}, "401": {"description": "Authentication required"}},
            }
            if rule.endpoint in {"api_v1.books", "api_v1.members", "api_v1.history", "api_v1.stats"}:
                item[method.lower()]["security"] = [{"ApiKeyBearer": []}]
            parameters = []
            for name in rule.arguments:
                parameters.append({"name": name, "in": "path", "required": True, "schema": {"type": "string"}})
            if parameters:
                item[method.lower()]["parameters"] = parameters
    return {
        "openapi": "3.0.3",
        "info": {
            "title": app.config.get("API_TITLE", "Library Management System API"),
            "version": app.config.get("API_VERSION", "1.0.0"),
            "description": "HTTP routes for the institutional library management system.",
        },
        "servers": [{"url": "/"}],
        "components": {
            "securitySchemes": {
                "ApiKeyBearer": {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "Use a staff API key created from Staff preferences → API keys.",
                }
            }
        },
        "paths": paths,
    }


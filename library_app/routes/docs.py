"""Public API documentation endpoints."""

from flask import Blueprint, current_app, jsonify, render_template

from ..api.openapi import build_openapi

docs = Blueprint("docs", __name__)


@docs.get("/openapi.json")
def openapi_json():
    return jsonify(build_openapi(current_app))


@docs.get("/docs")
def swagger_ui():
    return render_template("swagger-ui.html")


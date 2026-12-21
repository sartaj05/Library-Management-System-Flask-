"""Consistent JSON response helpers."""

from flask import jsonify


def success(message, status=200, **payload):
    return jsonify(message=message, **payload), status

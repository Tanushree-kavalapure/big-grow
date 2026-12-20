"""Reusable helpers for the JSON REST APIs.

Every API returns either ``{"ok": true, "data": ...}`` or
``{"ok": false, "error": {"code": ..., "message": ..., "fields": {...}}}``.
"""
import re

from flask import jsonify, request


class ApiError(Exception):
    def __init__(self, message, status=400, code="bad_request", fields=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.fields = fields or {}


class NotFound(ApiError):
    def __init__(self, message="Not found."):
        super().__init__(message, 404, "not_found")


class Forbidden(ApiError):
    def __init__(self, message="You do not have permission to do that."):
        super().__init__(message, 403, "forbidden")


class Conflict(ApiError):
    def __init__(self, message):
        super().__init__(message, 409, "conflict")


def ok(data=None, status=200, **extra):
    payload = {"ok": True, "data": data}
    payload.update(extra)
    return jsonify(payload), status


def error_response(err):
    body = {"ok": False, "error": {"code": err.code, "message": err.message}}
    if err.fields:
        body["error"]["fields"] = err.fields
    return jsonify(body), err.status


def is_api_request():
    return request.path.startswith("/api/") or request.accept_mimetypes.best == "application/json"


def json_body():
    data = request.get_json(silent=True)
    if data is None:
        data = request.form.to_dict() if request.form else {}
    if not isinstance(data, dict):
        raise ApiError("Request body must be a JSON object.")
    return data


# Validation ------------------------------------------------------------------

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^\+?[0-9][0-9\s\-]{6,18}$")
POSTAL_RE = re.compile(r"^[A-Za-z0-9\- ]{3,10}$")


class Validator:
    """Collects field errors so a form can show them all at once."""

    def __init__(self, data):
        self.data = data
        self.errors = {}
        self.clean = {}

    def _raw(self, field):
        value = self.data.get(field)
        if isinstance(value, str):
            value = value.strip()
        return value

    def string(self, field, required=True, max_len=200, min_len=0, pattern=None, message=None, label=None):
        value = self._raw(field)
        label = label or field.replace("_", " ").capitalize()
        if value in (None, ""):
            if required:
                self.errors[field] = f"{label} is required."
            else:
                self.clean[field] = None
            return self
        value = str(value)
        if len(value) > max_len:
            self.errors[field] = f"{label} must be at most {max_len} characters."
        elif len(value) < min_len:
            self.errors[field] = f"{label} must be at least {min_len} characters."
        elif pattern is not None and not pattern.match(value):
            self.errors[field] = message or f"{label} is not valid."
        else:
            self.clean[field] = value
        return self

    def integer(self, field, required=True, min_value=None, max_value=None, label=None):
        value = self._raw(field)
        label = label or field.replace("_", " ").capitalize()
        if value in (None, ""):
            if required:
                self.errors[field] = f"{label} is required."
            else:
                self.clean[field] = None
            return self
        try:
            if isinstance(value, bool):
                raise ValueError
            number = int(value)
            if isinstance(value, float) and value != number:
                raise ValueError
        except (TypeError, ValueError):
            self.errors[field] = f"{label} must be a whole number."
            return self
        if min_value is not None and number < min_value:
            self.errors[field] = f"{label} must be at least {min_value}."
        elif max_value is not None and number > max_value:
            self.errors[field] = f"{label} must be at most {max_value}."
        else:
            self.clean[field] = number
        return self

    def money(self, field, required=True, label=None):
        """Accept a rupee amount like 49.5 and store paise."""
        value = self._raw(field)
        label = label or field.replace("_", " ").capitalize()
        if value in (None, ""):
            if required:
                self.errors[field] = f"{label} is required."
            else:
                self.clean[field] = None
            return self
        try:
            amount = round(float(value) * 100)
        except (TypeError, ValueError):
            self.errors[field] = f"{label} must be a number."
            return self
        if amount < 0 or amount > 10_000_000:
            self.errors[field] = f"{label} must be between 0 and 1,00,000."
        else:
            self.clean[field] = amount
        return self

    def boolean(self, field, default=None):
        value = self.data.get(field, default)
        if isinstance(value, str):
            value = value.strip().lower() in ("1", "true", "yes", "on")
        self.clean[field] = None if value is None else bool(value)
        return self

    def choice(self, field, choices, required=True, label=None):
        value = self._raw(field)
        label = label or field.replace("_", " ").capitalize()
        if value in (None, ""):
            if required:
                self.errors[field] = f"{label} is required."
            else:
                self.clean[field] = None
            return self
        if value not in choices:
            self.errors[field] = f"{label} must be one of: {', '.join(choices)}."
        else:
            self.clean[field] = value
        return self

    def present(self, field):
        return field in self.data

    def validate(self):
        if self.errors:
            raise ApiError("Please correct the highlighted fields.", 422, "validation_error", self.errors)
        return self.clean

# SPDX-License-Identifier: GPL-3.0-or-later
"""Pydantic v2 compatibility layer for the Android APK.

Chaquopy has no pydantic-core wheel (pydantic 2 needs a Rust extension), so
the Android server ships pydantic 1.10.  The shared server code only uses a
handful of pydantic 2 APIs; patch them onto BaseModel / the pydantic module
before any models are defined.
"""
from __future__ import annotations

import json

import pydantic
from pydantic import BaseModel

if not hasattr(BaseModel, "model_dump"):

    def _model_dump(
        self,
        *,
        mode: str = "python",
        include=None,
        exclude=None,
        by_alias: bool = False,
        exclude_unset: bool = False,
        exclude_defaults: bool = False,
        exclude_none: bool = False,
        **kwargs,
    ):
        args = dict(
            include=include,
            exclude=exclude,
            by_alias=by_alias,
            exclude_unset=exclude_unset,
            exclude_defaults=exclude_defaults,
            exclude_none=exclude_none,
        )
        if mode == "json":
            return json.loads(self.json(**args))
        if mode != "python":
            raise ValueError(f"unsupported model_dump mode: {mode!r}")
        return self.dict(**args)

    def _model_dump_json(self, *, indent: int | None = None, **kwargs) -> str:
        return self.json(indent=indent, **kwargs)

    @classmethod
    def _model_validate(cls, obj, **kwargs):
        return cls.parse_obj(obj)

    @classmethod
    def _model_validate_json(cls, json_data, **kwargs):
        return cls.parse_raw(json_data)

    BaseModel.model_dump = _model_dump
    BaseModel.model_dump_json = _model_dump_json
    BaseModel.model_validate = _model_validate
    BaseModel.model_validate_json = _model_validate_json


if not hasattr(pydantic, "model_validator"):
    from pydantic import root_validator

    def model_validator(*, mode: str = "after"):
        if mode != "after":
            raise NotImplementedError("Android pydantic v1 shim supports mode='after' only")

        def decorator(fn):
            def _after(cls, values):
                inst = cls.construct(**values)
                result = fn(inst)
                if result is None:
                    result = inst
                return result.__dict__

            return root_validator(skip_on_failure=True)(_after)

        return decorator

    pydantic.model_validator = model_validator

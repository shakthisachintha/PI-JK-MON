"""Automation rules: list (with live state, templates and the form schema), create, update, delete.

Changes need the control PIN (X-Control-Pin), like inverter settings.
"""

from __future__ import annotations

from fastapi import APIRouter, Header, Request

from ..inverter.controls import ControlError
from .common import AppContext, client_of


def make_router(ctx: AppContext) -> APIRouter:
    r = APIRouter(prefix="/api/rules", tags=["rules"])

    def engine():
        if ctx.rules is None:
            raise ControlError("automation rules need the inverter ([inverter] enabled = true)", 404)
        return ctx.rules

    def check_pin(request: Request, pin: str | None) -> None:
        ctx.controller.guard.check(client_of(request), pin)

    @r.get("")
    def list_rules(request: Request):
        return engine().view(client_of(request))

    @r.post("")
    async def create_rule(request: Request, body: dict, x_control_pin: str | None = Header(None)):
        e = engine()
        check_pin(request, x_control_pin)
        return await e.create(body)

    @r.put("/{rule_id}")
    async def update_rule(rule_id: int, request: Request, body: dict, x_control_pin: str | None = Header(None)):
        e = engine()
        check_pin(request, x_control_pin)
        return await e.update(rule_id, body)

    @r.delete("/{rule_id}")
    async def delete_rule(rule_id: int, request: Request, x_control_pin: str | None = Header(None)):
        e = engine()
        check_pin(request, x_control_pin)
        await e.delete(rule_id)
        return {"deleted": rule_id}

    return r

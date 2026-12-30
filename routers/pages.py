"""Hamıya açıq səhifələr: ana səhifə və haqqımızda."""
from fastapi import APIRouter, Request

import plans
from config import templates

router = APIRouter()


@router.get("/")
def home_page(request: Request):
    all_p = plans.all_plans()
    return templates.TemplateResponse(
        request=request,
        name="home.html",
        context={
            "plans": [all_p[k] for k in plans.PLAN_KEYS if k in all_p],
        },
    )


@router.get("/about")
def about_page(request: Request):
    return templates.TemplateResponse(request=request, name="about.html")
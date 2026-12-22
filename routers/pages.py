"""Hamıya açıq səhifələr: ana səhifə və haqqımızda."""
from fastapi import APIRouter, Request

from config import templates

router = APIRouter()


@router.get("/")
def home_page(request: Request):
    return templates.TemplateResponse(request=request, name="home.html")


@router.get("/about")
def about_page(request: Request):
    return templates.TemplateResponse(request=request, name="about.html")
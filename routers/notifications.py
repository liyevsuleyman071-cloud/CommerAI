"""Mesajlar, AI qeydləri və sifarişlər səhifəsi."""
from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from config import templates
from database import (
    get_orders,
    get_seller_notifications,
    mark_notifications_read,
    update_order_status,
)
from security import get_user_id

router = APIRouter()


@router.get("/notifications")
def notifications_page(request: Request):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)

    notes = get_seller_notifications(user_id, limit=100)
    orders = get_orders(user_id, limit=100)

    # Səhifə açıldıqda oxunmamışları oxundu kimi qeyd edirik
    mark_notifications_read(user_id)

    return templates.TemplateResponse(
        request=request,
        name="notifications.html",
        context={"notes": notes, "orders": orders},
    )


@router.post("/notifications/orders/{order_id}/status")
def change_order_status(request: Request, order_id: int, status: str = Form()):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)

    update_order_status(user_id, order_id, status)
    return RedirectResponse("/notifications#orders", status_code=303)
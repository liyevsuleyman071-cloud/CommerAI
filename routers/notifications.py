"""Bildirişlər səhifəsi: sifarişlər və AI qeydləri."""
from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from config import invalidate_unread, templates
from database import (
    clear_notes,
    delete_notification,
    delete_order,
    get_orders,
    get_seller_notifications,
    mark_notifications_read,
    update_order_status,
)
from security import get_user_id

router = APIRouter()


def _do(request: Request, action, tab: str):
    """Girişi yoxlayır, əməliyyatı edir və həmin bölməyə qaytarır."""
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)
    url = f"/notifications?tab={tab}"
    try:
        action(user_id)
    except Exception as error:
        print("Bildiriş əməliyyatı alınmadı:", type(error).__name__, error)
        url += "&err=1"
    return RedirectResponse(url, status_code=303)


@router.get("/notifications")
def notifications_page(request: Request):
    user_id = get_user_id(request)
    if not user_id:
        return RedirectResponse("/login", status_code=303)

    try:
        orders = get_orders(user_id, limit=100)
    except Exception as error:
        print("Sifarişlər oxunmadı:", type(error).__name__, error)
        orders = []
    # Sifariş bildirişləri sifarişlər siyahısında onsuz da görünür
    try:
        notes = [n for n in get_seller_notifications(user_id, limit=100) if n.get("kind") != "order"]
    except Exception as error:
        print("Bildirişlər oxunmadı:", type(error).__name__, error)
        notes = []
    try:
        mark_notifications_read(user_id)
        invalidate_unread(user_id)
    except Exception as error:
        print("Bildirişlər oxunmuş kimi işarələnmədi:", type(error).__name__, error)

    return templates.TemplateResponse(
        request=request,
        name="notifications.html",
        context={"notes": notes, "orders": orders,
                 "tab": "notes" if request.query_params.get("tab") == "notes" else "orders",
                 "error": request.query_params.get("err")},
    )


@router.post("/notifications/orders/{order_id}/status")
def change_order_status(request: Request, order_id: int, status: str = Form()):
    return _do(request, lambda uid: update_order_status(uid, order_id, status), "orders")


@router.post("/notifications/orders/{order_id}/delete")
def remove_order(request: Request, order_id: int):
    return _do(request, lambda uid: delete_order(uid, order_id), "orders")


@router.post("/notifications/notes/clear")
def remove_all_notes(request: Request):
    return _do(request, clear_notes, "notes")


@router.post("/notifications/notes/{note_id}/delete")
def remove_note(request: Request, note_id: str):
    return _do(request, lambda uid: delete_notification(uid, note_id), "notes")
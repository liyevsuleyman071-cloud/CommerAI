"""Admin paneli (/admin). Yalnız .env-də ADMIN_IDS siyahısında olan istifadəçilər görür."""
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

import database as db
from config import templates
from security import get_user_id, is_admin

router = APIRouter()
NO_STORE = {"Cache-Control": "no-store"}


def require_admin(request: Request) -> str:
    user_id = get_user_id(request)
    # Admin olmayana səhifənin mövcudluğunu da bildirmirik
    if not user_id or not is_admin(user_id):
        raise HTTPException(status_code=404)
    return user_id


@router.get("/admin")
def admin_home(request: Request, q: str = ""):
    require_admin(request)
    users = db.admin_list_users()
    counts = db.admin_product_counts()
    needle = q.strip().lower()
    shown = [u for u in users if not needle or any(
        needle in str(u.get(k) or "").lower() for k in ("name", "shop_name", "phone", "id"))]
    stats = {
        "İstifadəçi": len(users),
        "Bloklanan": sum(1 for u in users if u.get("is_blocked")),
        "Sosial qoşan": sum(1 for u in users if any(u.get(f"{p}_id") for p in db.ADMIN_PLATFORMS)),
        "Məhsul": db.admin_count("products"),
        "AI çat mesajı": db.admin_count("messages"),
        "Sosial mesaj": db.admin_count("social_messages"),
    }
    return templates.TemplateResponse(
        request=request, name="admin.html", headers=NO_STORE,
        context={"users": shown, "counts": counts, "stats": stats, "q": q,
                 "platforms": db.ADMIN_PLATFORMS},
    )


@router.get("/admin/users/{target_id}")
def admin_user(request: Request, target_id: UUID):
    require_admin(request)
    target = db.admin_get_user(str(target_id))
    if not target:
        raise HTTPException(status_code=404)
    return templates.TemplateResponse(
        request=request, name="admin_user.html", headers=NO_STORE,
        context={"u": target, "products": db.get_products(str(target_id), limit=500),
                 "platforms": db.ADMIN_PLATFORMS, "target_is_admin": is_admin(str(target_id))},
    )


@router.post("/admin/users/{target_id}/block/{state}")
def admin_block(request: Request, target_id: UUID, state: int):
    admin_id = require_admin(request)
    if not is_admin(str(target_id)):  # admini (özünü də) bloklamaq olmaz
        db.admin_set_blocked(str(target_id), bool(state))
        print(f"ADMIN {admin_id}: istifadəçi {target_id} blok={bool(state)}")
    return RedirectResponse(f"/admin/users/{target_id}", status_code=303)


@router.post("/admin/users/{target_id}/products/{product_id}/delete")
def admin_delete_product(request: Request, target_id: UUID, product_id: int):
    admin_id = require_admin(request)
    db.delete_product(str(target_id), product_id)
    print(f"ADMIN {admin_id}: {target_id} istifadəçisinin {product_id} məhsulu silindi")
    return RedirectResponse(f"/admin/users/{target_id}", status_code=303)
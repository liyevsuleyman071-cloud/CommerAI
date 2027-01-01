"""Admin paneli (/admin). Yalnız .env-də ADMIN_IDS siyahısında olan istifadəçilər görür."""
import math
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

import database as db
import plans
from config import templates
from security import check_rate, get_user_id, is_admin

router = APIRouter()
NO_STORE = {"Cache-Control": "no-store"}


def require_admin(request: Request, mutate: bool = False) -> str:
    user_id = get_user_id(request)
    if not user_id or not is_admin(user_id):
        raise HTTPException(status_code=404)
    if mutate and check_rate(f"admin_mut:{user_id}", [(60, 60)])[0]:
        raise HTTPException(status_code=429)
    return user_id


@router.get("/admin/plans")
def admin_plans(request: Request):
    require_admin(request)
    return templates.TemplateResponse(
        request=request,
        name="admin_plans.html",
        headers=NO_STORE,
        context={
            "plans": list(plans.all_plans().values()),
            "limit_names": plans.LIMITS,
            "feature_names": plans.FEATURES,
            "ok": request.query_params.get("ok"),
            "error": "Saxlanmadı. SQL faylını işlətdiyinizi və ədədləri yoxlayın."
            if request.query_params.get("err") else None,
        },
    )


@router.post("/admin/plans/{key}")
async def admin_save_plan(request: Request, key: str):
    admin_id = await run_in_threadpool(require_admin, request, True)
    if key not in plans.PLAN_KEYS:
        raise HTTPException(status_code=404)
    form = await request.form()
    try:
        name = str(form["name"]).strip()[:40] or key
        price = float(form["price"])
        if not math.isfinite(price) or price < 0:
            raise ValueError
        price = round(price, 2)
        limits = {k: max(-1, int(form[f"limit_{k}"])) for k in plans.LIMITS}
        features = {k: f"feature_{k}" in form for k in plans.FEATURES}
        await run_in_threadpool(plans.save_plan, key, name, price, features, limits)
    except Exception as error:
        print("Paket saxlanmadı:", type(error).__name__)
        return RedirectResponse("/admin/plans?err=1", status_code=303)
    print(f"ADMIN {admin_id}: paket {key} dəyişdirildi")
    return RedirectResponse("/admin/plans?ok=1", status_code=303)


@router.post("/admin/users/{target_id}/plan")
async def admin_user_plan(request: Request, target_id: UUID):
    admin_id = await run_in_threadpool(require_admin, request, True)
    if not await run_in_threadpool(db.admin_get_user, str(target_id)):
        raise HTTPException(status_code=404)

    form = await request.form()
    plan = str(form.get("plan", ""))
    if plan not in plans.PLAN_KEYS:
        raise HTTPException(status_code=400)

    # Xüsusiyyət istisnaları: "on" / "off" paketi üstələyir, boş isə paketə görədir
    overrides = {
        k: form[f"feature_{k}"] == "on"
        for k in plans.FEATURES
        if form.get(f"feature_{k}") in ("on", "off")
    }
    # Sayla limit istisnaları: rəqəm yazılıbsa paketi üstələyir (-1 = limitsiz), boş isə paketə görədir
    limit_overrides = {}
    for k in plans.LIMITS:
        raw = str(form.get(f"limit_{k}") or "").strip()
        if raw != "":
            try:
                limit_overrides[k] = max(-1, int(raw))
            except ValueError:
                pass

    await run_in_threadpool(plans.set_user_plan, str(target_id), plan, overrides, limit_overrides)
    print(f"ADMIN {admin_id}: {target_id} paket={plan} f={overrides} l={limit_overrides}")
    return RedirectResponse(f"/admin/users/{target_id}?ok=1", status_code=303)


@router.get("/admin")
def admin_home(request: Request, q: str = ""):
    require_admin(request)
    users = db.admin_list_users()
    counts = db.admin_product_counts()
    needle = q.strip().lower()
    shown = [
        u for u in users
        if not needle or any(needle in str(u.get(k) or "").lower() for k in ("name", "shop_name", "phone", "id"))
    ]
    stats = {
        "İstifadəçi": len(users),
        "Bloklanan": sum(1 for u in users if u.get("is_blocked")),
        "Sosial qoşan": sum(1 for u in users if any(u.get(f"{p}_id") for p in db.ADMIN_PLATFORMS)),
        "Məhsul": db.admin_count("products"),
        "AI çat mesajı": db.admin_count("messages"),
        "Sosial mesaj": db.admin_count("social_messages"),
    }
    return templates.TemplateResponse(
        request=request,
        name="admin.html",
        headers=NO_STORE,
        context={"users": shown, "counts": counts, "stats": stats, "q": q, "platforms": db.ADMIN_PLATFORMS},
    )


@router.get("/admin/users/{target_id}")
def admin_user(request: Request, target_id: UUID):
    require_admin(request)
    target = db.admin_get_user(str(target_id))
    if not target:
        raise HTTPException(status_code=404)
    return templates.TemplateResponse(
        request=request,
        name="admin_user.html",
        headers=NO_STORE,
        context={
            "u": target,
            "products": db.get_products(str(target_id), limit=500),
            "platforms": db.ADMIN_PLATFORMS,
            "target_is_admin": is_admin(str(target_id)),
            "mine": plans.access(str(target_id)),
            "plans": plans.all_plans(),
            "usage": plans.usage(str(target_id)),
            "feature_names": plans.FEATURES,
            "limit_names": plans.LIMITS,
            "ok": request.query_params.get("ok"),
        },
    )


@router.post("/admin/users/{target_id}/block/{state}")
def admin_block(request: Request, target_id: UUID, state: int):
    admin_id = require_admin(request, mutate=True)
    if state not in (0, 1):
        raise HTTPException(status_code=400)
    if str(target_id) != admin_id and not is_admin(str(target_id)):
        db.admin_set_blocked(str(target_id), bool(state))
        print(f"ADMIN {admin_id}: istifadəçi {target_id} blok={bool(state)}")
    return RedirectResponse(f"/admin/users/{target_id}", status_code=303)


@router.post("/admin/users/{target_id}/products/{product_id}/delete")
def admin_delete_product(request: Request, target_id: UUID, product_id: int):
    admin_id = require_admin(request, mutate=True)
    try:
        db.delete_product(str(target_id), product_id)
        print(f"ADMIN {admin_id}: {target_id} istifadəçisinin {product_id} məhsulu silindi")
    except Exception as error:
        print("Admin məhsul silinmədi:", type(error).__name__)
    return RedirectResponse(f"/admin/users/{target_id}", status_code=303)
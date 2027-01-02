"""System settings and audit log routes."""

from fastapi import APIRouter, Depends, File, Query, UploadFile
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.api.redaction import cost_redacting_route
from app.api.uploads import read_upload
from app.core.database import get_db
from app.models.auth import User
from app.schemas.settings import (
    AuditLogOut,
    NegativeStockSettingRequest,
    ReturnDaysRequest,
    ShopDayRequest,
    SystemSettingOut,
    SystemSettingUpdateRequest,
    UnitAddRequest,
)
from app.services.logo_service import set_logo
from app.services.settings_service import (
    add_allowed_unit,
    get_system_settings,
    list_audit_logs,
    remove_allowed_unit,
    set_return_days,
    set_shop_day_end,
    update_system_settings,
)
from app.services.stock_policy_service import set_company_negative_stock

router = APIRouter(
    # Audit details can hold minimum prices.
    prefix="/settings", tags=["settings"], route_class=cost_redacting_route()
)


@router.get("", response_model=SystemSettingOut)
def get_settings_endpoint(
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SystemSettingOut:
    return SystemSettingOut.model_validate(get_system_settings(db))


@router.patch("", response_model=SystemSettingOut)
def update_settings_endpoint(
    payload: SystemSettingUpdateRequest,
    current_user: User = Depends(require_permission("settings:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SystemSettingOut:
    return SystemSettingOut.model_validate(
        update_system_settings(db, payload, actor=current_user)
    )


@router.put("/negative-stock", response_model=SystemSettingOut)
def set_negative_stock_endpoint(
    payload: NegativeStockSettingRequest,
    current_user: User = Depends(require_permission("stock:negative_allow")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SystemSettingOut:
    """Allow or stop sales below zero stock; the reason goes to the audit log."""
    return SystemSettingOut.model_validate(
        set_company_negative_stock(
            db, allow=payload.allow, reason=payload.reason, actor_id=current_user.id
        )
    )


@router.put("/shop-day", response_model=SystemSettingOut)
def set_shop_day_endpoint(
    payload: ShopDayRequest,
    # The service also asks for the Super Admin role.
    current_user: User = Depends(require_permission("settings:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SystemSettingOut:
    """The time the shop day ends; sales before it count for the day before."""
    return SystemSettingOut.model_validate(
        set_shop_day_end(db, payload.shop_day_ends_at, actor=current_user)
    )


@router.put("/return-days", response_model=SystemSettingOut)
def set_return_days_endpoint(
    payload: ReturnDaysRequest,
    current_user: User = Depends(require_permission("settings:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SystemSettingOut:
    """Until how many days after the sale goods may come back."""
    return SystemSettingOut.model_validate(
        set_return_days(db, payload.return_days, actor_id=current_user.id)
    )


@router.post("/units", response_model=SystemSettingOut)
def add_unit_endpoint(
    payload: UnitAddRequest,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SystemSettingOut:
    return SystemSettingOut.model_validate(
        add_allowed_unit(db, unit=payload.unit, actor_id=current_user.id)
    )


@router.delete("/units/{unit}", response_model=SystemSettingOut)
def remove_unit_endpoint(
    unit: str,
    current_user: User = Depends(require_permission("settings:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SystemSettingOut:
    return SystemSettingOut.model_validate(
        remove_allowed_unit(db, unit=unit, actor_id=current_user.id)
    )


@router.get("/audit-logs", response_model=list[AuditLogOut])
def get_audit_logs_endpoint(
    limit: int = Query(default=100, ge=1, le=500),
    current_user: User = Depends(require_permission("audit:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[AuditLogOut]:
    return list_audit_logs(db, user=current_user, limit=limit)


@router.put("/logo", response_model=SystemSettingOut)
def set_shop_logo_endpoint(
    file: UploadFile = File(...),  # noqa: B008
    current_user: User = Depends(require_permission("settings:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SystemSettingOut:
    """The logo on printed papers."""
    return SystemSettingOut.model_validate(
        set_logo(db, branch_id=None, data=read_upload(file), actor_id=current_user.id)
    )


@router.delete("/logo", response_model=SystemSettingOut)
def remove_shop_logo_endpoint(
    current_user: User = Depends(require_permission("settings:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SystemSettingOut:
    return SystemSettingOut.model_validate(
        set_logo(db, branch_id=None, data=None, actor_id=current_user.id)
    )

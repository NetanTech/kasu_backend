import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import BusinessContext, get_business, get_current_user, require
from app.api.responses import json_download
from app.core.db import get_db
from app.core.tenancy import set_tenant, system_scope
from app.models import Business, BusinessMember, Product, ProductAlias, ProductUnit, User
from app.models.enums import AnalyticsEventName, MemberRole, Permission
from app.schemas.business import (
    AliasIn,
    BusinessCreate,
    BusinessOut,
    BusinessUpdate,
    ProductCreate,
    ProductOut,
    ProductUnitIn,
    ProductUnitOut,
    ProductUnitsOut,
    ProductUpdate,
)
from app.schemas.deletion import BusinessDeleteIn, DeletionOut
from app.services.deletion import delete_business, remove_source_files
from app.services.export import business_export
from app.services.memory import AliasConflict, add_product_alias, resolve_product
from app.services.normalization import from_minor, to_minor
from app.services.product_metrics import emit_once
from app.services.units import (
    UnitDefinitionError,
    canonical_unit,
    custom_factors,
    define_unit,
    has_quantities,
)

router = APIRouter(prefix="/businesses", tags=["businesses"])


def _out(business: Business, role: MemberRole) -> BusinessOut:
    return BusinessOut(
        id=business.id,
        name=business.name,
        sector=business.sector,
        country=business.country,
        currency=business.currency,
        created_at=business.created_at,
        opening_cash=from_minor(business.opening_cash_minor),
        opening_cash_as_of=business.opening_cash_as_of,
        role=role,
    )


@router.post("", response_model=BusinessOut, status_code=status.HTTP_201_CREATED)
def create_business(
    body: BusinessCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> BusinessOut:
    # The new business is its own tenant from the first statement, so no system scope is needed.
    business_id = uuid.uuid4()
    set_tenant(db, business_id)
    business = Business(
        id=business_id,
        name=body.name.strip(),
        sector=body.sector,
        country=body.country.upper(),
        currency=body.currency.upper(),
        created_by=user.id,
        opening_cash_minor=to_minor(body.opening_cash) if body.opening_cash is not None else 0,
        opening_cash_as_of=body.opening_cash_as_of,
    )
    db.add(business)
    db.flush()
    db.add(BusinessMember(business_id=business.id, user_id=user.id, role=MemberRole.OWNER))
    emit_once(db, business.id, AnalyticsEventName.SIGNUP, user_id=user.id, source="create_business")
    db.commit()
    return _out(business, MemberRole.OWNER)


@router.get("", response_model=list[BusinessOut])
def list_businesses(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> list[BusinessOut]:
    # Cross-tenant by design: the user's own memberships, across every business they're on.
    with system_scope(db):
        rows = db.execute(
            select(Business, BusinessMember.role)
            .join(BusinessMember, BusinessMember.business_id == Business.id)
            .where(BusinessMember.user_id == user.id)
            .order_by(Business.created_at)
        ).all()
    return [_out(b, role) for b, role in rows]


@router.get("/{business_id}", response_model=BusinessOut)
def get_business_detail(ctx: BusinessContext = Depends(get_business)) -> BusinessOut:
    return _out(ctx.business, ctx.role)


@router.get("/{business_id}/export")
def export_business(
    ctx: BusinessContext = Depends(require(Permission.MANAGE_BUSINESS)),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """Everything KASU holds for this business, as one JSON file (PRD §31). Owner only."""
    return json_download(business_export(db, ctx.business), f"kasu-business-{ctx.id}.json")


@router.delete("/{business_id}", response_model=DeletionOut)
def delete_business_route(
    body: BusinessDeleteIn,
    ctx: BusinessContext = Depends(require(Permission.MANAGE_BUSINESS)),
    db: Session = Depends(get_db),
) -> DeletionOut:
    """Permanently delete this business, its records and its uploaded files. Owner only. A
    receipt (what was removed, when, by whom) is kept. Export first: this can't be undone."""
    if body.confirm_name.strip() != ctx.business.name.strip():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Type the business name exactly to confirm"
        )
    business_id = ctx.id
    receipt = delete_business(db, ctx.business, ctx.user)
    db.commit()
    remove_source_files(business_id)
    return DeletionOut(receipt_id=receipt.id, record_counts=receipt.record_counts)


@router.patch("/{business_id}", response_model=BusinessOut)
def update_business(
    body: BusinessUpdate,
    ctx: BusinessContext = Depends(require(Permission.MANAGE_BUSINESS)),
    db: Session = Depends(get_db),
) -> BusinessOut:
    updates = body.model_dump(exclude_unset=True)
    if "opening_cash" in updates:
        ctx.business.opening_cash_minor = to_minor(updates.pop("opening_cash"))
    if "opening_cash_as_of" in updates:
        ctx.business.opening_cash_as_of = updates.pop("opening_cash_as_of")
    for name, value in updates.items():
        setattr(ctx.business, name, value)
    db.commit()
    return _out(ctx.business, ctx.role)


# ----------------------------------------------------------------- products (Business Memory)


@router.get("/{business_id}/products", response_model=list[ProductOut])
def list_products(
    ctx: BusinessContext = Depends(get_business), db: Session = Depends(get_db)
) -> list[Product]:
    return list(
        db.scalars(select(Product).where(Product.business_id == ctx.id).order_by(Product.name))
    )


@router.post(
    "/{business_id}/products",
    response_model=ProductOut,
    status_code=status.HTTP_201_CREATED,
)
def create_product(
    body: ProductCreate,
    ctx: BusinessContext = Depends(require(Permission.RECORD)),
    db: Session = Depends(get_db),
) -> Product:
    """Add a product to the catalogue. Sales and purchases still create products on their own."""
    found = resolve_product(db, ctx.id, body.name, create=False)
    if found.entity is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"{found.entity.name} is already in the catalogue"
        )
    if found.suggestion:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            found.issue or f"{body.name.strip()} looks like {found.suggestion}",
        )
    created = resolve_product(db, ctx.id, body.name, create=True, force_new=True)
    if created.entity is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            created.issue or "Could not add that product",
        )
    if body.unit:
        created.entity.unit = canonical_unit(body.unit)
    if body.category:
        created.entity.category = body.category
    db.commit()
    db.refresh(created.entity)
    return created.entity


def _product(db: Session, ctx: BusinessContext, product_id: uuid.UUID) -> Product:
    product = db.scalar(
        select(Product).where(Product.id == product_id, Product.business_id == ctx.id)
    )
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Product not found")
    return product


@router.patch("/{business_id}/products/{product_id}", response_model=ProductOut)
def update_product(
    product_id: uuid.UUID,
    body: ProductUpdate,
    ctx: BusinessContext = Depends(require(Permission.RECORD)),
    db: Session = Depends(get_db),
) -> Product:
    product = _product(db, ctx, product_id)
    updates = body.model_dump(exclude_unset=True)
    if "unit" in updates:
        updates["unit"] = canonical_unit(updates["unit"])
        changing = product.unit is not None and updates["unit"] != product.unit
        if changing and has_quantities(db, product.id):
            db.rollback()
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"{product.name} already has quantities in {product.unit}. Changing its unit "
                "would reinterpret them. Define the new unit as a pack size instead.",
            )
    for name, value in updates.items():
        setattr(product, name, value)
    if body.name:
        try:
            add_product_alias(db, product, body.name)
        except AliasConflict as exc:
            db.rollback()
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    db.commit()
    return product


def _units_out(db: Session, product: Product) -> ProductUnitsOut:
    rows = db.scalars(
        select(ProductUnit).where(ProductUnit.product_id == product.id).order_by(ProductUnit.unit)
    )
    return ProductUnitsOut(
        base_unit=product.unit,
        units=[ProductUnitOut(unit=r.unit, base_quantity=r.factor) for r in rows],
    )


@router.get("/{business_id}/products/{product_id}/units", response_model=ProductUnitsOut)
def list_product_units(
    product_id: uuid.UUID,
    ctx: BusinessContext = Depends(get_business),
    db: Session = Depends(get_db),
) -> ProductUnitsOut:
    return _units_out(db, _product(db, ctx, product_id))


@router.post(
    "/{business_id}/products/{product_id}/units",
    response_model=ProductUnitsOut,
    status_code=status.HTTP_201_CREATED,
)
def define_product_unit(
    product_id: uuid.UUID,
    body: ProductUnitIn,
    ctx: BusinessContext = Depends(require(Permission.RECORD)),
    db: Session = Depends(get_db),
) -> ProductUnitsOut:
    """Teach KASU a pack size: '1 bag = 50 kg'. Quantities in bags are then stored in kg."""
    product = _product(db, ctx, product_id)
    unit, size_unit = canonical_unit(body.unit), canonical_unit(body.size_unit)
    if product.unit is None:
        # Nothing recorded yet: the unit the pack is measured in becomes the canonical unit.
        product.unit = size_unit
    try:
        stored, factor = define_unit(
            product.unit, unit, body.size, size_unit, custom_factors(db, product.id)
        )
    except UnitDefinitionError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    row = db.scalar(
        select(ProductUnit).where(ProductUnit.product_id == product.id, ProductUnit.unit == stored)
    )
    factor = factor.quantize(Decimal("0.000001"))
    if factor <= 0:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "That size is too small")
    if row is None:
        db.add(ProductUnit(business_id=ctx.id, product_id=product.id, unit=stored, factor=factor))
    else:
        row.factor = factor
    db.commit()
    return _units_out(db, product)


@router.post(
    "/{business_id}/products/{product_id}/aliases",
    response_model=list[str],
    status_code=status.HTTP_201_CREATED,
)
def add_alias(
    product_id: uuid.UUID,
    body: AliasIn,
    ctx: BusinessContext = Depends(require(Permission.RECORD)),
    db: Session = Depends(get_db),
) -> list[str]:
    """Teach KASU that another spelling ("one bag rice") means this product."""
    product = _product(db, ctx, product_id)
    try:
        add_product_alias(db, product, body.alias)
        db.commit()
    except (AliasConflict, IntegrityError) as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    return list(
        db.scalars(select(ProductAlias.alias_key).where(ProductAlias.product_id == product.id))
    )

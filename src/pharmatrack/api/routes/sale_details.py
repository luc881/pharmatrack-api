from fastapi import Depends, HTTPException, APIRouter
from typing import Annotated, Optional
from sqlalchemy.orm import Session
from starlette import status
from decimal import Decimal
from pharmatrack.types.sales import SaleStatusEnum

from ...db.session import get_db, db_dependency
from ...models.sale_details.schemas import (
    SaleDetailCreate,
    SaleDetailResponse,
    SaleDetailUpdate,
    PaginatedResponse,
    PaginationParams,
)
from ...models.sale_details.orm import SaleDetail
from ...models.sales.orm import Sale


def _check_max_discount(product, quantity, discount, price_unit=None) -> None:
    """El descuento de línea no puede superar el tope del producto (%) ni el
    importe de la línea (una línea negativa restaba al total de la venta)."""
    if not discount:
        return
    price = Decimal(product.price_retail) if price_unit is None else price_unit
    if Decimal(discount) > price * Decimal(quantity):
        raise HTTPException(status_code=400, detail="El descuento no puede ser mayor que el importe de la línea.")
    if product.max_discount is None:
        return
    max_abs = (price * Decimal(quantity)
               * Decimal(str(product.max_discount)) / Decimal(100))
    if Decimal(discount) > max_abs:
        raise HTTPException(
            status_code=400,
            detail=(
                f"El descuento máximo para {product.title} es "
                f"{product.max_discount:g}% (${max_abs:.2f} en esta línea)"
            ),
        )
from ...models.products.orm import Product
from ...utils.permissions import (
    CAN_READ_SALE_DETAILS,
    CAN_CREATE_SALE_DETAILS,
    CAN_UPDATE_SALE_DETAILS,
    CAN_DELETE_SALE_DETAILS,
)
from ...utils.sales_calculations import recalc_sale_totals
from pharmatrack.utils.pagination import paginate


def build_sale_detail(db, sale: Sale, line) -> SaleDetail:
    """Arma la línea (precio, impuesto y total salen del producto) y la agrega
    a la sesión, sin commit. `line` trae product_id, quantity, discount y
    description. La usan POST /saledetails y POST /sales/checkout."""
    product = db.query(Product).filter(Product.id == line.product_id).first()
    if not product:
        raise HTTPException(status_code=404, detail="Associated product not found")

    # el precio al vuelo (venta rápida, ya validado en checkout) o el del producto
    custom = getattr(line, "unit_price", None)
    price_unit = Decimal(product.price_retail) if custom is None else Decimal(custom)
    _check_max_discount(product, line.quantity, line.discount or 0, price_unit)

    line_subtotal = (price_unit * Decimal(line.quantity)) - Decimal(line.discount or 0)

    tax = Decimal(0)
    if product.tax_percentage:
        tax = (line_subtotal * Decimal(product.tax_percentage)) / Decimal(100)

    new_detail = SaleDetail(
        sale_id=sale.id,
        product_id=product.id,
        quantity=line.quantity,
        price_unit=price_unit,
        discount=line.discount or 0,
        tax=tax,
        total=line_subtotal + tax,
        description=line.description,
    )
    db.add(new_detail)
    return new_detail


router = APIRouter(
    prefix="/saledetails",
    tags=["Sale Details"]
)


# =========================================================
# GET /
# =========================================================
@router.get(
    "",
    response_model=PaginatedResponse[SaleDetailResponse],
    summary="List all sale details",
    status_code=status.HTTP_200_OK,
    dependencies=CAN_READ_SALE_DETAILS,
)
def read_all(db: db_dependency, pagination: PaginationParams = Depends(), sale_id: Optional[int] = None):
    query = db.query(SaleDetail)
    if sale_id is not None:
        query = query.filter(SaleDetail.sale_id == sale_id)
    return paginate(query.order_by(SaleDetail.id.desc()), pagination)


# =========================================================
# POST /
# =========================================================
@router.post(
    "",
    response_model=SaleDetailResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=CAN_CREATE_SALE_DETAILS,
)
def create(sale_detail: SaleDetailCreate, db: db_dependency):
    sale = db.query(Sale).filter(Sale.id == sale_detail.sale_id).first()
    if not sale:
        raise HTTPException(status_code=404, detail="Associated sale not found")

    if sale.status != SaleStatusEnum.DRAFT:
        raise HTTPException(
            status_code=400,
            detail="Cannot add details to a non-draft sale",
        )

    new_detail = build_sale_detail(db, sale, sale_detail)
    db.flush()
    recalc_sale_totals(db, sale)
    db.commit()
    db.refresh(new_detail)
    return new_detail


# =========================================================
# PUT /{sale_detail_id}
# =========================================================
@router.put(
    "/{sale_detail_id}",
    response_model=SaleDetailResponse,
    dependencies=CAN_UPDATE_SALE_DETAILS,
)
def update(sale_detail_id: int, sale_detail: SaleDetailUpdate, db: db_dependency):
    detail = db.query(SaleDetail).filter(SaleDetail.id == sale_detail_id).first()
    if not detail:
        raise HTTPException(status_code=404, detail="Sale detail not found")

    sale = detail.sale
    if sale.status != SaleStatusEnum.DRAFT:
        raise HTTPException(
            status_code=400,
            detail="Cannot modify details of a non-draft sale",
        )

    data = sale_detail.model_dump(exclude_unset=True)
    product = detail.product

    if "product_id" in data:
        product = db.query(Product).filter(Product.id == data["product_id"]).first()
        if not product:
            raise HTTPException(status_code=404, detail="Associated product not found")
        detail.product_id = product.id
        detail.price_unit = Decimal(product.price_retail)

    if "quantity" in data:
        detail.quantity = data["quantity"]
    if "discount" in data:
        detail.discount = data["discount"]
    if "description" in data:
        detail.description = data["description"]

    _check_max_discount(product, detail.quantity, detail.discount)

    line_subtotal = (detail.price_unit * detail.quantity) - detail.discount

    tax = Decimal(0)
    if product.tax_percentage:
        tax = (line_subtotal * Decimal(product.tax_percentage)) / Decimal(100)

    detail.tax = tax
    detail.total = line_subtotal + tax

    recalc_sale_totals(db, sale)
    db.commit()
    db.refresh(detail)
    return detail


# =========================================================
# DELETE /{sale_detail_id}
# =========================================================
@router.delete(
    "/{sale_detail_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=CAN_DELETE_SALE_DETAILS,
)
def delete(sale_detail_id: int, db: db_dependency):
    detail = db.query(SaleDetail).filter(SaleDetail.id == sale_detail_id).first()
    if not detail:
        raise HTTPException(status_code=404, detail="Sale detail not found")

    sale = detail.sale
    if sale.status != SaleStatusEnum.DRAFT:
        raise HTTPException(
            status_code=400,
            detail="Cannot delete details of a non-draft sale",
        )

    db.delete(detail)
    db.flush()
    recalc_sale_totals(db, sale)
    db.commit()
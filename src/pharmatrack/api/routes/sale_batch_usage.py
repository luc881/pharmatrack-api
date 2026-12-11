from fastapi import APIRouter, Depends, HTTPException, Request
from typing import Annotated, List, Optional
from sqlalchemy.orm import Session, joinedload
from starlette import status

from ...db.session import get_db, db_dependency
from ...models.sale_batch_usage.orm import SaleBatchUsage
from ...models.sale_batch_usage.schemas import (
    SaleBatchUsageCreate,
    SaleBatchUsageResponse,
    SaleBatchUsageDetailsResponse,
)
from ...models.sale_details.orm import SaleDetail
from ...models.product_batch.orm import ProductBatch
from ...utils.permissions import (
    CAN_READ_SALE_BATCH_USAGES,
    CAN_CREATE_SALE_BATCH_USAGES,
    CAN_DELETE_SALE_BATCH_USAGES,
)
from ...utils.rate_limit import limiter, LIMIT_WRITE


router = APIRouter(
    prefix="/sale-batch-usages",
    tags=["Sale Batch Usages"],
)


# =========================================================
# GET /
# =========================================================
@router.get(
    "",
    response_model=List[SaleBatchUsageResponse],
    summary="List all sale-batch usages",
    description="Retrieve all records linking sale details with product batches. Filter by sale_id to get all usages for a specific sale.",
    status_code=status.HTTP_200_OK,
    dependencies=CAN_READ_SALE_BATCH_USAGES,
)
def read_all(db: db_dependency, sale_id: Optional[int] = None):
    query = db.query(SaleBatchUsage)
    if sale_id is not None:
        query = (
            query
            .join(SaleDetail, SaleBatchUsage.sale_detail_id == SaleDetail.id)
            .filter(SaleDetail.sale_id == sale_id)
        )
    return query.all()


# =========================================================
# GET /{usage_id}
# =========================================================
@router.get(
    "/{usage_id}",
    response_model=SaleBatchUsageDetailsResponse,
    summary="Get sale-batch usage details",
    description="Retrieve a single sale-batch usage record with batch and sale detail info.",
    status_code=status.HTTP_200_OK,
    dependencies=CAN_READ_SALE_BATCH_USAGES,
)
def read_by_id(usage_id: int, db: db_dependency):
    usage = (
        db.query(SaleBatchUsage)
        .options(
            joinedload(SaleBatchUsage.batch),
            joinedload(SaleBatchUsage.sale_detail),
        )
        .filter(SaleBatchUsage.id == usage_id)
        .first()
    )
    if not usage:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sale batch usage not found",
        )
    return usage


def _ensure_draft(detail) -> None:
    from pharmatrack.types.sales import SaleStatusEnum
    if detail is None or detail.sale is None or detail.sale.status != SaleStatusEnum.DRAFT:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Solo se cambian los lotes de una venta en borrador.")


# =========================================================
# POST /
# =========================================================
@router.post(
    "",
    response_model=SaleBatchUsageResponse,
    summary="Create a sale-batch usage",
    description="Register which batch was used for a sale detail line. Stock is deducted when the sale is completed.",
    status_code=status.HTTP_201_CREATED,
    dependencies=CAN_CREATE_SALE_BATCH_USAGES,
)
@limiter.limit(LIMIT_WRITE)
def create(request: Request, payload: SaleBatchUsageCreate, db: db_dependency):
    detail = db.get(SaleDetail, payload.sale_detail_id)
    if not detail:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Sale detail {payload.sale_detail_id} not found",
        )
    batch = db.get(ProductBatch, payload.batch_id)
    if not batch:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Product batch {payload.batch_id} not found",
        )
    # Cancelar y devolver regresan stock según estos usos: un uso suelto en una
    # venta cobrada, o de otro producto, inflaba el lote que quisieras
    _ensure_draft(detail)
    if batch.product_id != detail.product_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="El lote no es del producto de esa línea.")
    used = sum(float(u.quantity_used) for u in detail.batch_usages)
    if used + float(payload.quantity_used) > float(detail.quantity):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Los lotes asignados pasan la cantidad de la línea.")
    usage = SaleBatchUsage(**payload.model_dump())
    db.add(usage)
    db.commit()
    db.refresh(usage)
    return usage


# =========================================================
# DELETE /{usage_id}
# =========================================================
@router.delete(
    "/{usage_id}",
    summary="Delete a sale-batch usage",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=CAN_DELETE_SALE_BATCH_USAGES,
)
@limiter.limit(LIMIT_WRITE)
def delete(request: Request, usage_id: int, db: db_dependency):
    usage = db.get(SaleBatchUsage, usage_id)
    if not usage:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sale batch usage not found",
        )
    _ensure_draft(db.get(SaleDetail, usage.sale_detail_id))
    db.delete(usage)
    db.commit()

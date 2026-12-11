from fastapi import Depends, HTTPException, APIRouter
from typing import Annotated, Optional
from sqlalchemy.orm import Session
from ...db.session import get_db, db_dependency
from starlette import status
from datetime import datetime, timezone
from ...models.sale_payments.schemas import SalePaymentCreate, SalePaymentResponse, SalePaymentUpdate
from ...models.sale_payments.orm import SalePayment
from ...utils.permissions import CAN_READ_SALE_PAYMENTS, CAN_CREATE_SALE_PAYMENTS, CAN_UPDATE_SALE_PAYMENTS, CAN_DELETE_SALE_PAYMENTS
from ...models.sales.orm import Sale
from pharmatrack.types.sales import SaleStatusEnum


def _draft_sale(db, sale_id: int) -> Sale:
    # Un pago de una venta ya cobrada no se toca: cambiar efectivo por tarjeta
    # (o borrarlo) descuadraba el corte de caja. Igual que sale_details.
    sale = db.query(Sale).filter(Sale.id == sale_id).first()
    if not sale:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Associated sale not found")
    if sale.status != SaleStatusEnum.DRAFT:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Solo se cambian los pagos de una venta en borrador.")
    return sale



router = APIRouter(
    prefix="/salepayments",
    tags=["Sale Payments"]
)

@router.get(
    "",
    response_model=list[SalePaymentResponse],
    summary="List all sale payments",
    description="Retrieve all sale payments currently stored in the database.",
    status_code=status.HTTP_200_OK,
    dependencies=CAN_READ_SALE_PAYMENTS
)
def read_all(db: db_dependency, sale_id: Optional[int] = None):
    query = db.query(SalePayment).filter(SalePayment.deleted_at.is_(None))
    if sale_id is not None:
        query = query.filter(SalePayment.sale_id == sale_id)
    return query.all()

@router.post(
    "",
    response_model=SalePaymentResponse,
    summary="Create a new sale payment",
    description="Create a new sale payment with the provided details.",
    status_code=status.HTTP_201_CREATED,
    dependencies=CAN_CREATE_SALE_PAYMENTS
)
def create(sale_payment: SalePaymentCreate, db: db_dependency):
    _draft_sale(db, sale_payment.sale_id)

    new_sale_payment = SalePayment(**sale_payment.model_dump())
    db.add(new_sale_payment)
    db.commit()
    db.refresh(new_sale_payment)
    return new_sale_payment

@router.put(
    "/{sale_payment_id}",
    response_model=SalePaymentResponse,
    summary="Update a sale payment",
    description="Update the details of an existing sale payment by its ID.",
    status_code=status.HTTP_200_OK,
    dependencies=CAN_UPDATE_SALE_PAYMENTS
)
def update(sale_payment_id: int, sale_payment: SalePaymentUpdate, db: db_dependency):
    existing_sale_payment = db.query(SalePayment).filter(SalePayment.id == sale_payment_id).first()
    if not existing_sale_payment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sale payment not found")

    if sale_payment.sale_id is not None and sale_payment.sale_id != existing_sale_payment.sale_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Un pago no se mueve a otra venta.")
    _draft_sale(db, existing_sale_payment.sale_id)

    for key, value in sale_payment.model_dump(exclude_unset=True).items():
        setattr(existing_sale_payment, key, value)

    db.commit()
    db.refresh(existing_sale_payment)
    return existing_sale_payment

@router.delete(
    "/{sale_payment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a sale payment",
    description="Soft delete a sale payment by its ID.",
    dependencies=CAN_DELETE_SALE_PAYMENTS
)
def delete(sale_payment_id: int, db: db_dependency):
    existing_sale_payment = db.query(SalePayment).filter(SalePayment.id == sale_payment_id).first()
    if not existing_sale_payment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sale payment not found")
    _draft_sale(db, existing_sale_payment.sale_id)

    existing_sale_payment.deleted_at = datetime.now(timezone.utc)
    db.commit()
    return
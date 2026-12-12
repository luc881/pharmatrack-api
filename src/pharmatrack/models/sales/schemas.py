from typing import Optional, List, TYPE_CHECKING
from datetime import datetime, timezone
from decimal import Decimal
from pydantic import BaseModel, Field, ConfigDict, field_validator

from pharmatrack.models.products.schemas import PaginatedResponse, PaginationParams
from pharmatrack.models.sale_payments.schemas import SalePaymentBase
from pharmatrack.types.sales import SaleStatusEnum
from pharmatrack.utils.mx_day import UtcDatetime


# =========================================================
# 🔹 Base
# =========================================================
class SaleBase(BaseModel):
    user_id: int = Field(..., gt=0, description="ID del usuario que realizó la venta")
    branch_id: int = Field(..., gt=0, description="ID de la sucursal")

    subtotal: Decimal = Field(..., ge=0, description="Subtotal de la venta")
    tax: Decimal = Field(0, ge=0, description="Impuestos aplicados")
    discount: Decimal = Field(0, ge=0, description="Descuento aplicado")
    total: Decimal = Field(..., ge=0, description="Total de la venta")

    status: SaleStatusEnum = Field(
        SaleStatusEnum.COMPLETED,
        description="Estado de la venta"
    )

    description: Optional[str] = Field(None, description="Descripción de la venta")


# =========================================================
# 🟢 Create
# =========================================================
class SaleCreate(BaseModel):
    user_id: int = Field(..., gt=0)
    branch_id: int = Field(..., gt=0)
    description: Optional[str] = None

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "user_id": 1,
                "branch_id": 2,
                "description": "Venta de medicamentos varios"
            }
        }
    )


# =========================================================
# 🟢 Checkout: la venta completa en una sola petición
# =========================================================
class SaleCheckoutItem(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: Decimal = Field(..., gt=0)
    discount: Decimal = Field(0, ge=0)
    description: Optional[str] = Field(None, max_length=500)
    # Precio al vuelo de la venta rápida (solo admin): esta línea se cobra a
    # este precio; el producto no cambia
    unit_price: Optional[Decimal] = Field(None, ge=0)

    model_config = ConfigDict(extra="forbid")


class SaleCheckout(BaseModel):
    branch_id: int = Field(..., gt=0)
    description: Optional[str] = None
    items: List[SaleCheckoutItem] = Field(..., min_length=1, max_length=300)
    payments: List[SalePaymentBase] = Field(default_factory=list, max_length=20)
    idempotency_key: Optional[str] = Field(None, min_length=8, max_length=64)
    # Hora real de la venta cuando se sube después (venta rápida sin internet)
    sold_at: Optional[datetime] = None

    model_config = ConfigDict(extra="forbid")

    @field_validator("sold_at")
    @classmethod
    def sold_at_utc_capped_at_now(cls, v):
        if v is None:
            return v
        # La base guarda UTC sin zona; sin zona se asume que ya viene en UTC
        if v.tzinfo is not None:
            v = v.astimezone(timezone.utc).replace(tzinfo=None)
        # Reloj del dispositivo adelantado: se recorta a la hora del servidor.
        # Rechazarla dejaría sin registrar una venta que ya se cobró.
        return min(v, datetime.now(timezone.utc).replace(tzinfo=None))


# =========================================================
# 🔹 Corte por dueño (productos propios y en consigna)
# =========================================================
class OwnerCutProduct(BaseModel):
    product_id: int
    title: str
    units: float
    amount: Decimal


class OwnerCut(BaseModel):
    consignor_id: Optional[int] = None  # None = propio
    owner: str
    units: float
    amount: Decimal
    products: List[OwnerCutProduct]


# =========================================================
# 🟡 Update
# =========================================================
class SaleUpdate(BaseModel):
    user_id: Optional[int] = Field(None, gt=0)
    branch_id: Optional[int] = Field(None, gt=0)

    subtotal: Optional[Decimal] = Field(None, ge=0)
    tax: Optional[Decimal] = Field(None, ge=0)
    discount: Optional[Decimal] = Field(None, ge=0)
    total: Optional[Decimal] = Field(None, ge=0)

    status: Optional[SaleStatusEnum] = Field(None, description="Estado de la venta")

    description: Optional[str] = None

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "status": "cancelled",
                "description": "Venta cancelada por error"
            }
        }
    )


# =========================================================
# 🔵 Response
# =========================================================
class SaleResponse(SaleBase):
    id: int
    date_sale: UtcDatetime
    created_at: UtcDatetime
    updated_at: UtcDatetime

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "example": {
                "id": 15,
                "user_id": 1,
                "branch_id": 2,
                "subtotal": "100.00",
                "tax": "16.00",
                "discount": "5.00",
                "total": "111.00",
                "status": "completed",
                "description": "Venta de medicamentos varios",
                "date_sale": "2025-02-10T14:30:00",
                "created_at": "2025-02-10T14:30:00",
                "updated_at": "2025-02-10T14:30:00"
            }
        }
    )


# =========================================================
# 🧩 Response con relaciones
# =========================================================
class SaleDetailResponse(SaleResponse):
    user: Optional["UserResponse"] = None
    branch: Optional["BranchResponse"] = None

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "example": {
                "id": 15,
                "total": "111.00",
                "status": "completed",
                "branch": {
                    "id": 2,
                    "name": "Sucursal Centro"
                },
                "user": {
                    "id": 1,
                    "name": "Juan Pérez"
                }
            }
        }
    )


# =========================================================
# 🔁 Forward references
# =========================================================
if TYPE_CHECKING:
    from ..users.schemas import UserResponse
    from ..branches.schemas import BranchResponse


# =========================================================
# 🔁 Re-exportar para uso en el router
# =========================================================
__all__ = [
    "SaleBase",
    "SaleCreate",
    "SaleCheckout",
    "SaleUpdate",
    "SaleResponse",
    "SaleDetailResponse",
    "PaginatedResponse",
    "PaginationParams",
]
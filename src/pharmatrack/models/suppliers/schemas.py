from typing import Optional
from datetime import datetime
from pydantic import BaseModel, Field, EmailStr, ConfigDict, field_validator
from pharmatrack.models.products.schemas import PaginatedResponse, PaginationParams
from pharmatrack.types.suppliers import SupplierNameStr, SupplierRFCStr, SupplierPhoneStr
from pharmatrack.utils.normalize import norm_title
from pharmatrack.types.common import LogoURL


__all__ = ["PaginatedResponse", "PaginationParams"]


# =========================================================
# 🔹 Base
# =========================================================
class SupplierBase(BaseModel):
    name: SupplierNameStr = Field(..., description="Nombre o razón social del proveedor")
    logo: LogoURL = None
    email: Optional[EmailStr] = Field(None, description="Correo electrónico")
    phone: SupplierPhoneStr = Field(None, description="Teléfono de contacto")
    address: Optional[str] = Field(None, max_length=250, description="Dirección")
    rfc: Optional[SupplierRFCStr] = Field(None, description="RFC / identificación tributaria")
    is_active: bool = Field(True, description="Estado del proveedor")
    # ticket propio en la venta rápida (un ticket por dueño); vacío = no se imprime
    ticket_prefix: Optional[str] = Field(None, pattern=r"^[A-Za-z0-9]{0,6}$", description="Prefijo del folio: BD → BD-…")
    ticket_lines: Optional[str] = Field(None, max_length=400, description="Datos de contacto, uno por renglón")
    ticket_qr_url: Optional[str] = Field(None, pattern=r"^https?://", max_length=255, description="URL del QR del ticket")

    @field_validator("name")
    @classmethod
    def normalize_name(cls, v: str) -> str:
        return norm_title(v)


# =========================================================
# 🟢 Create
# =========================================================
class SupplierCreate(SupplierBase):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "name": "Distribuidora ABC S.A.",
                "logo": "https://example.com/logo.png",
                "email": "contacto@abc.com",
                "phone": "+52 555-123-4567",
                "address": "Av. Reforma 123, CDMX",
                "rfc": "ABC123456789",
                "is_active": True,
            }
        },
    )


# =========================================================
# 🟡 Update
# =========================================================
class SupplierUpdate(BaseModel):
    name: Optional[SupplierNameStr] = None
    logo: LogoURL = None
    email: Optional[EmailStr] = None
    phone: SupplierPhoneStr = None
    address: Optional[str] = Field(None, max_length=250)
    rfc: Optional[SupplierRFCStr] = None
    is_active: Optional[bool] = None
    # ticket propio en la venta rápida (un ticket por dueño); vacío = no se imprime
    ticket_prefix: Optional[str] = Field(None, pattern=r"^[A-Za-z0-9]{0,6}$", description="Prefijo del folio: BD → BD-…")
    ticket_lines: Optional[str] = Field(None, max_length=400, description="Datos de contacto, uno por renglón")
    ticket_qr_url: Optional[str] = Field(None, pattern=r"^https?://", max_length=255, description="URL del QR del ticket")

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, v):
        return norm_title(v) if v is not None else v

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "name": "Distribuidora ABC S.A. de C.V.",
                "phone": "+52 555-987-6543",
                "is_active": False,
            }
        },
    )


# =========================================================
# 🔵 Response
# =========================================================
class SupplierResponse(SupplierBase):
    # Al leer, lo guardado tal cual (la validación es al escribir)
    logo: Optional[str] = None
    id: int
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


    model_config = ConfigDict(extra="forbid")
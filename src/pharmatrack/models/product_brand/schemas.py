from typing import Optional, List, TYPE_CHECKING
from datetime import datetime
from pydantic import BaseModel, Field, ConfigDict, field_validator, model_validator

from pharmatrack.utils.slugify import slugify
from pharmatrack.utils.normalize import norm_title
from ..products.schemas import ProductSimpleResponse, PaginatedResponse, PaginationParams
from pharmatrack.types.common import LogoURL



# =========================================================
# 🔹 Base schema
# =========================================================
class ProductBrandBase(BaseModel):
    name: str = Field(..., max_length=200)
    logo: LogoURL = None

    @field_validator("name")
    @classmethod
    def normalize_name(cls, v: str) -> str:
        return norm_title(v)


# =========================================================
# 🟢 Create
# =========================================================
class ProductBrandCreate(ProductBrandBase):
    slug: Optional[str] = Field(None, exclude=True)

    @model_validator(mode="after")
    def generate_slug(self) -> "ProductBrandCreate":
        self.slug = slugify(self.name)
        return self

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "name": "Genoma Lab",
                "logo": "https://example.com/logos/genomalab.png"
            }
        }
    )


# =========================================================
# 🟡 Update
# =========================================================
class ProductBrandUpdate(BaseModel):
    name: Optional[str] = Field(None, max_length=200)
    logo: LogoURL = None
    slug: Optional[str] = Field(None, exclude=True)

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, v):
        return norm_title(v) if v is not None else v

    @model_validator(mode="after")
    def generate_slug_if_name_changed(self) -> "ProductBrandUpdate":
        if self.name is not None:
            self.slug = slugify(self.name)
        return self

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "name": "Genoma Lab - Nueva Imagen",
                "logo": "https://example.com/logos/genomalab_v2.png"
            }
        }
    )


# =========================================================
# 🔵 Response simple
# =========================================================
class ProductBrandResponse(ProductBrandBase):
    # Al leer, lo guardado tal cual (la validación es al escribir)
    logo: Optional[str] = None
    id: int
    slug: str
    created_at: Optional[datetime]

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "example": {
                "id": 1,
                "name": "Genoma Lab",
                "slug": "genoma-lab",
                "logo": "https://example.com/logos/genomalab.png",
                "created_at": "2024-02-12T10:00:00Z"
            }
        }
    )


# =========================================================
# 🧩 Detailed response (con productos)
# =========================================================
class ProductBrandDetailsResponse(ProductBrandResponse):
    products: Optional[List[ProductSimpleResponse]] = None

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "example": {
                "id": 1,
                "name": "Genoma Lab",
                "slug": "genoma-lab",
                "logo": "https://example.com/logos/genomalab.png",
                "created_at": "2024-02-12T10:00:00Z",
                "products": [
                    {
                        "id": 10,
                        "title": "Paracetamol 500mg",
                        "sku": "PARA500",
                        "price_retail": 25.0,
                        "is_active": True
                    }
                ]
            }
        }
    )


# =========================================================
# 🔁 Forward references
# =========================================================
if TYPE_CHECKING:
    from ..products.schemas import ProductSimpleResponse


# =========================================================
# 🔁 Re-exportar para uso en el router
# =========================================================
__all__ = [
    "ProductBrandBase",
    "ProductBrandCreate",
    "ProductBrandUpdate",
    "ProductBrandResponse",
    "ProductBrandDetailsResponse",
    "PaginatedResponse",
    "PaginationParams",
]
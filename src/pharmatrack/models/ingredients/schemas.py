from typing import Optional
from datetime import datetime
from pydantic import BaseModel, Field, ConfigDict, field_validator, model_validator
import re

from pharmatrack.types.ingredients import (
    IngredientTitleStr,
    IngredientDescriptionStr,
)
from pharmatrack.models.products.schemas import PaginatedResponse, PaginationParams
from pharmatrack.utils.slugify import slugify
from pharmatrack.utils.normalize import norm_lower


# =========================================================
# 🔹 Base  (sin validación de formato — aplica a respuestas)
# =========================================================
class IngredientBase(BaseModel):
    name: str = Field(min_length=1, max_length=250)
    description: Optional[IngredientDescriptionStr] = None


# =========================================================
# 🟢 Create
# =========================================================
class IngredientCreate(IngredientBase):
    # Restrict format on input only
    name: IngredientTitleStr

    # slug is auto-generated from name, not exposed to the user
    slug: Optional[str] = Field(None, exclude=True)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, v: str) -> str:
        v = norm_lower(v)
        if not re.fullmatch(r"^[a-z0-9áéíóúüñ.,_()\- ]+$", v):
            raise ValueError("Nombre de ingrediente inválido")
        return v

    @model_validator(mode="after")
    def generate_slug(self) -> "IngredientCreate":
        self.slug = slugify(self.name)
        return self

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "name": "paracetamol",
                "description": "Analgesic and antipyretic"
            }
        }
    )


# =========================================================
# 🟡 Update
# =========================================================
class IngredientUpdate(BaseModel):
    # Mismos topes que al crear: si no, la respuesta no podía serializarlos
    name: Optional[str] = Field(None, min_length=1, max_length=250)
    description: Optional[IngredientDescriptionStr] = None
    slug: Optional[str] = Field(None, exclude=True)

    @field_validator("name")
    @classmethod
    def normalize_optional(cls, v):
        if v is None:
            return v
        v = norm_lower(v)
        if not re.fullmatch(r"^[a-z0-9áéíóúüñ.,_()\- ]+$", v):
            raise ValueError("Nombre de ingrediente inválido")
        return v

    @model_validator(mode="after")
    def generate_slug_if_name_changed(self) -> "IngredientUpdate":
        if self.name is not None:
            self.slug = slugify(self.name)
        return self

    model_config = ConfigDict(extra="forbid")


# =========================================================
# 🔵 Response
# =========================================================
class IngredientResponse(IngredientBase):
    id: int
    slug: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# =========================================================
# 🔁 Re-exportar para uso en el router
# =========================================================
__all__ = [
    "IngredientBase",
    "IngredientCreate",
    "IngredientUpdate",
    "IngredientResponse",
    "PaginatedResponse",
    "PaginationParams",
]
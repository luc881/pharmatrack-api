from typing import Optional
from datetime import datetime
from pydantic import BaseModel, Field, ConfigDict

from ..products.schemas import PaginatedResponse, PaginationParams


class SensorReadingCreate(BaseModel):
    # Rango del sensor (DHT22/SHT): fuera de eso no es una lectura real
    temperature: float = Field(..., ge=-40, le=85, allow_inf_nan=False, description="Temperatura en °C")
    humidity: float = Field(..., ge=0, le=100, allow_inf_nan=False, description="Humedad relativa en %")
    device_id: Optional[str] = Field(None, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$",
                                     description="Identificador del ESP32")

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "temperature": 23.5,
                "humidity": 61.2,
                "device_id": "esp32-farmacia-01"
            }
        }
    )


class SensorReadingResponse(BaseModel):
    id: Optional[int] = None
    temperature: Optional[float] = None
    humidity: Optional[float] = None
    recorded_at: Optional[datetime] = None
    device_id: Optional[str] = None
    # True while FastAPI is reachable but the sensor hasn't sent data yet
    offline: bool = False

    model_config = ConfigDict(from_attributes=True)


__all__ = [
    "SensorReadingCreate",
    "SensorReadingResponse",
    "PaginatedResponse",
    "PaginationParams",
]

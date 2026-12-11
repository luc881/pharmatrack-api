"""Tipos y enumeraciones para el dominio de animales."""
from enum import Enum


class AnimalSexEnum(str, Enum):
    MALE = "male"
    FEMALE = "female"
    UNKNOWN = "unknown"


class AnimalStatusEnum(str, Enum):
    AVAILABLE = "available"
    RESERVED = "reserved"
    SOLD = "sold"
    # Murió: lo pone una baja en la bitácora (y lo quita borrar esa baja)
    DECEASED = "deceased"
    # Ya no está (se escapó, se regaló, error de captura) pero tiene ventas: lo
    # pone «Eliminar» en vez de borrarlo, para no romper esas ventas
    ARCHIVED = "archived"


class AnimalPurposeEnum(str, Enum):
    SALE = "sale"           # en venta
    BREEDER = "breeder"     # pie de cría
    GROWING = "growing"     # en crianza


class SaleFormatEnum(str, Enum):
    INDIVIDUAL = "individual"   # ejemplar único con folio
    PACKAGE = "package"         # paquete de N (p. ej. isópodos x6)
    COLONY = "colony"           # cepa/colonia sin cantidad definida
    PIECE = "piece"             # iguales que se venden de uno en uno (insecto hoja, mantis):
                                # un registro con cantidad por variedad y sexo


class VarietyModeEnum(str, Enum):
    NAMED = "named"   # variedades con nombre: una por ejemplar (Glacier, Papaya) o nominal
    GENES = "genes"   # genes combinables: varios por ejemplar (Banana + Pastel)


class HusbandryStatusEnum(str, Enum):
    """Estado de manejo/cria (privado, no se expone al publico)."""
    ACTIVE = "active"     # en cultivo / produciendo
    PAUSED = "paused"     # pausado
    RETIRED = "retired"   # retirado / descontinuado

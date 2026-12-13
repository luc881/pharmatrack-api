"""Catálogo público de la tienda: solo lectura, sin autenticación.

El listado expone únicamente animales disponibles; el detalle responde
también reservados/vendidos (con su status) para que un link compartido
muestre "ya no disponible" en lugar de un 404. Los campos internos
(costos, producto gemelo, documentación legal) los recorta
PublicAnimalResponse.
"""
from typing import Optional

from fastapi import Depends, HTTPException, APIRouter

from ...db.session import db_dependency
from ...models.animals.orm import Animal, AnimalGroup
from ...models.animals.schemas import PublicAnimalResponse, AnimalGroupResponse
from .animals import _animals_query, _query_with_relations
from .animal_taxonomy import hidden_group_ids
from .settings import get_site_settings
from pharmatrack.types.animals import AnimalStatusEnum
from pharmatrack.utils.animal_records import not_emptied
from pharmatrack.utils.pagination import paginate, PaginationParams, PaginatedResponse


router = APIRouter(prefix="/public/animals", tags=["Public"])

# Murió o se archivó: no se anuncia ni como «vendido»
HIDDEN_STATUSES = (AnimalStatusEnum.DECEASED.value, AnimalStatusEnum.ARCHIVED.value)


# Declarado antes de /{animal_id} para que "groups" no intente parsearse como int
@router.get("/groups", response_model=list[AnimalGroupResponse],
            summary="Public: animal group hierarchy")
def public_list_groups(db: db_dependency):
    """Grupos visibles (con parent_id) para que el sitio arme las categorías raíz.
    Los grupos ocultos (y sus descendientes) no se exponen."""
    hidden = hidden_group_ids(db)
    query = db.query(AnimalGroup)
    if hidden:
        query = query.filter(~AnimalGroup.id.in_(hidden))
    return query.order_by(AnimalGroup.name).all()


@router.get("", response_model=PaginatedResponse[PublicAnimalResponse],
            summary="Public: list animals for sale")
def public_list_animals(
    db: db_dependency,
    species_id: Optional[int] = None,
    genus_id: Optional[int] = None,
    group_id: Optional[int] = None,
    include_unavailable: bool = False,
    pagination: PaginationParams = Depends(),
):
    # ponytail: reutiliza el armado de query interno; response_model recorta lo
    # privado y exclude_group_ids esconde los grupos marcados como no publicos.
    # Lo que se anuncia lo decide el switch del ejemplar (y su grupo): los de
    # especie y variedad solo anuncian su tarjeta cuando no hay ejemplares.
    query = _animals_query(
        db, species_id=species_id, genus_id=genus_id, group_id=group_id,
        animal_status=None if include_unavailable else AnimalStatusEnum.AVAILABLE,
        exclude_group_ids=hidden_group_ids(db),
    ).filter(Animal.show_public.is_(True), Animal.status.notin_(HIDDEN_STATUSES),
             Animal.purpose == "sale", not_emptied())
    page = paginate(query, pagination)
    show_stock = _stock_shown(db)
    page["data"] = [_public(a, show_stock) for a in page["data"]]
    return page


def _stock_shown(db) -> bool:
    """Las existencias exactas solo se publican con pago en línea; con cierre
    por WhatsApp el sitio solo dice disponible / agotado."""
    return get_site_settings(db)["checkout_mode"] == "online"


def _public(animal: Animal, show_stock: bool) -> PublicAnimalResponse:
    out = PublicAnimalResponse.model_validate(animal)
    if not show_stock:
        out.stock = None
    return out


@router.get("/{animal_id}", response_model=PublicAnimalResponse,
            summary="Public: animal detail")
def public_get_animal(animal_id: int, db: db_dependency):
    # vaciado al mover (activo en 0): mismo 404 que si no existiera
    animal = _query_with_relations(db).filter(Animal.id == animal_id, not_emptied()).first()
    # pie de cría y crianza no se anuncian: mismo 404 que un fallecido
    if not animal or animal.status in HIDDEN_STATUSES or animal.purpose != "sale":
        raise HTTPException(status_code=404, detail="Animal not found.")
    # Un grupo oculto también oculta el detalle (el listado ya lo excluye,
    # pero un link directo no debe seguir mostrando el animal)
    group_id = animal.species.genus.group_id if animal.species and animal.species.genus else None
    if group_id is not None and group_id in hidden_group_ids(db):
        raise HTTPException(status_code=404, detail="Animal not found.")
    # Mismas reglas que el listado: si el listado lo esconde, el enlace directo
    # tampoco debe servirlo. El status SI se conserva permisivo a proposito
    # (reservados y vendidos responden, para que un link compartido diga "ya no
    # disponible" en vez de 404).
    if not animal.show_public:
        raise HTTPException(status_code=404, detail="Animal not found.")
    return _public(animal, _stock_shown(db))

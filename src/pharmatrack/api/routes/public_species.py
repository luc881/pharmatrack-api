"""Especies del sitio con sus variedades (fotos y descripción).

Las usa la ficha de cuidados. Las tarjetas del catálogo NO salen de aquí:
salen de los ejemplares marcados para la tienda (/public/animals). Solo un
grupo oculto esconde una especie.
"""
from typing import List

from fastapi import APIRouter
from pydantic import ConfigDict
from sqlalchemy.orm import joinedload, selectinload

from ...db.session import db_dependency
from ...models.animals.orm import Genus, Species
from ...models.animals.schemas import MorphResponse, SpeciesResponse
from .animal_taxonomy import hidden_group_ids

router = APIRouter(prefix="/public/species", tags=["Public"])


class PublicSpeciesResponse(SpeciesResponse):
    """La especie con todas sus variedades anidadas."""

    morphs: List[MorphResponse] = []

    model_config = ConfigDict(from_attributes=True)


@router.get("", response_model=List[PublicSpeciesResponse],
            summary="Especies del sitio con sus variedades (fichas de cuidados)")
def public_list_species(db: db_dependency):
    query = db.query(Species).options(
        # PublicSpeciesResponse anida genus -> group (GenusResponse trae
        # AnimalGroupResponse); sin cargar hasta group, Pydantic dispara
        # una consulta perezosa por cada genero distinto al serializar.
        joinedload(Species.genus).joinedload(Genus.group),
        selectinload(Species.morphs),
    )
    hidden = hidden_group_ids(db)
    if hidden:
        # Mismo criterio que el listado de animales: un grupo raiz oculto
        # esconde en cascada todo lo que cuelga de el.
        hidden_genus_ids = db.query(Genus.id).filter(Genus.group_id.in_(hidden))
        query = query.filter(~Species.genus_id.in_(hidden_genus_ids))
    return query.order_by(Species.name.asc()).all()

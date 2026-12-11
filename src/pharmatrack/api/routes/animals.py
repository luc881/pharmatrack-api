"""CRUD de animales (individuos). Cada animal tiene un producto gemelo con un
lote de quantity=1, así se vende por el POS reutilizando todo el flujo de ventas."""
from typing import Optional

from fastapi import Depends, HTTPException, APIRouter, Query
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session, selectinload, joinedload
from starlette import status

from ...db.session import db_dependency
from ...models.animals.orm import Genus, Species, Morph, Animal, AnimalPhoto
from ...models.animals.schemas import AnimalCreate, AnimalUpdate, AnimalResponse, AnimalMove
from .animal_taxonomy import descendant_group_ids, hidden_group_ids
from .products import _check_consignor
from ...models.products.orm import Product
from ...models.sale_details.orm import SaleDetail
from ...utils.permissions import (
    CAN_READ_ANIMALS, CAN_CREATE_ANIMALS, CAN_UPDATE_ANIMALS, CAN_DELETE_ANIMALS,
)
from pharmatrack.types.animals import AnimalStatusEnum, AnimalPurposeEnum
from pharmatrack.utils.animal_records import (
    new_animal, set_animal_stock, find_bulk_sibling, move_animal, _animal_title,
)
from pharmatrack.utils.pagination import paginate, PaginationParams, PaginatedResponse
from pharmatrack.utils.slugify import slugify


router = APIRouter(prefix="/animals", tags=["Animals"])

BULK_FORMATS = ("package", "colony", "piece")
BULK_DUPLICATE_MSG = "Ya existe un registro de esa colonia para ese destino; ajusta su cantidad."


# =========================================================
# Helpers
# =========================================================
def _validate_morphs(db: Session, morph_ids: list[int], species: Species) -> list[Morph]:
    species_id = species.id
    if not morph_ids:
        return []
    # Variedades con nombre (Glacier, Papaya): el ejemplar es una sola, o nominal
    if species.variety_mode == "named" and len(set(morph_ids)) > 1:
        raise HTTPException(
            status_code=400,
            detail="Esta especie lleva una sola variedad por ejemplar. Para combinar varias, "
                   "cambia su tipo de variedades a «genes combinables».",
        )
    morphs = db.query(Morph).filter(Morph.id.in_(morph_ids)).all()
    if len(morphs) != len(set(morph_ids)):
        raise HTTPException(status_code=400, detail="One or more morphs not found.")
    wrong = [m.name for m in morphs if m.species_id != species_id]
    if wrong:
        raise HTTPException(
            status_code=400,
            detail=f"Morphs do not belong to the animal's species: {', '.join(wrong)}",
        )
    return morphs


def _query_with_relations(db: Session):
    return db.query(Animal).options(
        joinedload(Animal.species).joinedload(Species.genus).joinedload(Genus.group),
        selectinload(Animal.morphs),
        selectinload(Animal.photos),
        # la propiedad stock suma los lotes del producto gemelo
        selectinload(Animal.product).selectinload(Product.batches),
    )


def _validate_compare_at(price, compare_at):
    # La oferta solo tiene sentido si el precio anterior es mayor al actual
    if compare_at is not None and float(compare_at) <= float(price):
        raise HTTPException(
            status_code=400,
            detail="El precio anterior (tachado) debe ser mayor al precio actual.",
        )


def _validate_stock(species: Species, stock: int):
    # Los individuales tienen folio único: su stock es 1 (o 0 si ya no está).
    # Cantidades mayores son solo para especies en cepa/paquete.
    if stock > 1 and species.sale_format == "individual":
        raise HTTPException(
            status_code=400,
            detail="Solo las especies en cepa, paquete o por pieza aceptan stock mayor a 1.",
        )


# =========================================================
# GET /
# =========================================================
def _animals_query(db, species_id=None, genus_id=None, group_id=None,
                   animal_status=None, exclude_group_ids=None,
                   exclude_hidden_taxa=False, purpose=None):
    query = _query_with_relations(db)
    if species_id is not None:
        query = query.filter(Animal.species_id == species_id)
    if genus_id is not None:
        query = query.filter(
            Animal.species_id.in_(db.query(Species.id).filter(Species.genus_id == genus_id))
        )
    if group_id is not None:
        # Incluye animales de subgrupos (Arácnidos trae Tarántulas, Escorpiones…)
        genus_ids = db.query(Genus.id).filter(
            Genus.group_id.in_(descendant_group_ids(db, group_id))
        )
        query = query.filter(
            Animal.species_id.in_(db.query(Species.id).filter(Species.genus_id.in_(genus_ids)))
        )
    if exclude_group_ids:
        hidden_genus_ids = db.query(Genus.id).filter(Genus.group_id.in_(exclude_group_ids))
        hidden_species_ids = db.query(Species.id).filter(Species.genus_id.in_(hidden_genus_ids))
        query = query.filter(~Animal.species_id.in_(hidden_species_ids))
    # Opt-in a proposito: esta query la comparten el listado admin y el publico.
    # Si el filtro se aplicara siempre, una especie oculta desapareceria tambien
    # del dashboard y nadie podria volver a publicarla.
    if exclude_hidden_taxa:
        from sqlalchemy import and_, or_
        # La nominal y cada variedad se muestran por separado: un ejemplar sin
        # morph depende del switch de su especie; uno con morph, solo de sus
        # morphs (si CUALQUIERA esta oculto se esconde: sigue llevandolo, asi
        # que su ficha lo mostraria). Ocultar la nominal no esconde Glacier.
        visible_species = db.query(Species.id).filter(Species.show_public.is_(True))
        query = query.filter(
            Animal.show_public.is_(True),
            or_(
                and_(~Animal.morphs.any(), Animal.species_id.in_(visible_species)),
                and_(Animal.morphs.any(), ~Animal.morphs.any(Morph.show_public.is_(False))),
            ),
        )
    if animal_status is not None:
        query = query.filter(Animal.status == animal_status.value)
    if purpose is not None:
        query = query.filter(Animal.purpose == purpose.value)
    return query.order_by(Animal.id.desc())


@router.get("", response_model=PaginatedResponse[AnimalResponse],
            summary="List animals", dependencies=CAN_READ_ANIMALS)
def list_animals(
    db: db_dependency,
    species_id: Optional[int] = None,
    genus_id: Optional[int] = None,
    group_id: Optional[int] = None,
    animal_status: Optional[AnimalStatusEnum] = Query(None, alias="status"),
    purpose: Optional[AnimalPurposeEnum] = None,
    pagination: PaginationParams = Depends(),
):
    return paginate(
        _animals_query(db, species_id, genus_id, group_id, animal_status, purpose=purpose),
        pagination
    )


# =========================================================
# GET /{animal_id}
# =========================================================
@router.get("/{animal_id}", response_model=AnimalResponse,
            summary="Get animal by ID", dependencies=CAN_READ_ANIMALS)
def get_animal(animal_id: int, db: db_dependency):
    animal = _query_with_relations(db).filter(Animal.id == animal_id).first()
    if not animal:
        raise HTTPException(status_code=404, detail="Animal not found.")
    return animal


# =========================================================
# GET /{animal_id}/commitments
# =========================================================
@router.get("/{animal_id}/commitments", summary="Reserva, venta y entregas pendientes del ejemplar",
            dependencies=CAN_READ_ANIMALS)
def get_commitments(animal_id: int, db: db_dependency):
    from ...utils.animal_replacement import commitments

    animal = db.get(Animal, animal_id)
    if not animal:
        raise HTTPException(status_code=404, detail="Animal not found.")
    return commitments(db, animal)


# =========================================================
# POST /
# =========================================================
@router.post("", response_model=AnimalResponse, status_code=status.HTTP_201_CREATED,
             summary="Create an animal (auto-creates its POS product)",
             dependencies=CAN_CREATE_ANIMALS)
def create_animal(payload: AnimalCreate, db: db_dependency):
    species = db.get(Species, payload.species_id)
    if not species:
        raise HTTPException(status_code=400, detail="Species not found.")

    morphs = _validate_morphs(db, payload.morph_ids, species)
    _validate_stock(species, payload.stock)
    _validate_compare_at(payload.price, payload.compare_at_price)

    if payload.count > 1:
        if species.sale_format != "individual":
            raise HTTPException(status_code=400,
                                detail="Las cepas y paquetes ya llevan cantidad; usa el stock.")
        if payload.code:
            raise HTTPException(status_code=400,
                                detail="Con varios ejemplares el código se genera solo; deja el código vacío.")

    if payload.code and db.query(Animal.id).filter(Animal.code == payload.code).first():
        raise HTTPException(status_code=400, detail="An animal with this code already exists.")
    if payload.consignor_id is not None:
        _check_consignor(db, payload.consignor_id)

    if species.sale_format in BULK_FORMATS and find_bulk_sibling(
        db, (species.id, frozenset(m.id for m in morphs)), payload.purpose.value,
        sex=payload.sex.value if species.sale_format == "piece" else None,
    ):
        raise HTTPException(status_code=400, detail=BULK_DUPLICATE_MSG)

    # count > 1: ejemplares iguales en un solo commit (todos o ninguno); se
    # responde el primero
    created = [
        new_animal(
            db, species, morphs,
            purpose=payload.purpose.value, stock=payload.stock,
            price=payload.price, price_cost=payload.price_cost,
            compare_at_price=payload.compare_at_price, code=payload.code,
            sex=payload.sex.value, birth_date=payload.birth_date,
            description=payload.description, image=payload.image, photos=payload.photos,
            requires_legal_doc=payload.requires_legal_doc,
            legal_doc=payload.legal_doc, legal_doc_url=payload.legal_doc_url,
            quick_sale=payload.quick_sale, show_public=payload.show_public,
        )
        for _ in range(payload.count)
    ]
    for animal in created:
        animal.product.consignor_id = payload.consignor_id
    db.commit()

    return _query_with_relations(db).filter(Animal.id == created[0].id).first()


# =========================================================
# PUT /{animal_id}
# =========================================================
@router.put("/{animal_id}", response_model=AnimalResponse,
            summary="Update an animal", dependencies=CAN_UPDATE_ANIMALS)
def update_animal(animal_id: int, payload: AnimalUpdate, db: db_dependency):
    animal = db.get(Animal, animal_id)
    if not animal:
        raise HTTPException(status_code=404, detail="Animal not found.")

    final_species_id = payload.species_id if payload.species_id is not None else animal.species_id
    species = db.get(Species, final_species_id)
    if not species:
        raise HTTPException(status_code=400, detail="Species not found.")

    if payload.morph_ids is not None:
        animal.morphs = _validate_morphs(db, payload.morph_ids, species)
    elif payload.species_id is not None and payload.species_id != animal.species_id:
        wrong = [m.name for m in animal.morphs if m.species_id != final_species_id]
        if wrong:
            raise HTTPException(
                status_code=400,
                detail="Changing species invalidates current morphs; send morph_ids with the update.",
            )

    # Cambiar morphs o especie no puede chocar con otra colonia del mismo destino
    piece = species.sale_format == "piece"
    final_sex = payload.sex.value if payload.sex is not None else animal.sex
    if (species.sale_format in BULK_FORMATS
            and (payload.morph_ids is not None or payload.species_id is not None
                 or (piece and payload.sex is not None))
            and find_bulk_sibling(db, (species.id, frozenset(m.id for m in animal.morphs)),
                                  animal.purpose, exclude_id=animal.id,
                                  sex=final_sex if piece else None)):
        raise HTTPException(status_code=400, detail=BULK_DUPLICATE_MSG)

    if payload.code is not None and payload.code != animal.code:
        if db.query(Animal.id).filter(Animal.code == payload.code, Animal.id != animal_id).first():
            raise HTTPException(status_code=400, detail="An animal with this code already exists.")

    if payload.photos is not None:
        animal.photos = [AnimalPhoto(url=u) for u in payload.photos]

    # Un ejemplar que murió no vuelve a la venta cambiando el estado: se borra
    # la baja en la bitácora (o se resurte una cepa con stock)
    if (animal.status == AnimalStatusEnum.DECEASED.value and payload.status is not None
            and not payload.stock):
        raise HTTPException(
            status_code=400,
            detail="Este ejemplar murió. Para regresarlo, borra su baja en la bitácora.",
        )

    if payload.status == AnimalStatusEnum.RESERVED and animal.purpose != AnimalPurposeEnum.SALE.value:
        raise HTTPException(status_code=400, detail="Solo un animal en venta se puede apartar.")

    update_data = payload.model_dump(exclude_unset=True,
                                     exclude={"morph_ids", "photos", "stock", "quick_sale", "consignor_id"})
    for key, value in update_data.items():
        setattr(animal, key, value.value if hasattr(value, "value") else value)

    # Ajustar stock = reescribir el lote del producto gemelo (resurtir cepa)
    if payload.stock is not None:
        _validate_stock(species, payload.stock)
        set_animal_stock(db, animal, payload.stock)

    _validate_compare_at(animal.price, animal.compare_at_price)

    # Sincronizar el producto gemelo
    product = db.get(Product, animal.product_id)
    if product:
        product.price_retail = animal.price
        product.compare_at_price = animal.compare_at_price
        product.price_cost = animal.price_cost
        product.sku = animal.code
        product.description = animal.description
        product.image = animal.display_image
        if payload.quick_sale is not None:
            product.quick_sale = payload.quick_sale
        if "consignor_id" in payload.model_fields_set:
            _check_consignor(db, payload.consignor_id)
            product.consignor_id = payload.consignor_id
        title = _animal_title(species, animal.code, animal.morphs, animal.sex)
        if title != product.title:
            product.title = title
            product.slug = slugify(title)

    db.commit()
    return _query_with_relations(db).filter(Animal.id == animal_id).first()


# =========================================================
# POST /{animal_id}/move
# =========================================================
@router.post("/{animal_id}/move", response_model=list[AnimalResponse],
             summary="Mover a venta, pie de cría o crianza", dependencies=CAN_UPDATE_ANIMALS)
def move(animal_id: int, payload: AnimalMove, db: db_dependency):
    animal = db.get(Animal, animal_id)
    if not animal:
        raise HTTPException(status_code=404, detail="Animal not found.")
    try:
        ids = [a.id for a in move_animal(db, animal, payload.purpose.value,
                                         payload.quantity, payload.price)]
        db.commit()
    except Exception:
        # move_animal pudo hacer flush de un registro nuevo antes de fallar
        db.rollback()
        raise
    return [_query_with_relations(db).filter(Animal.id == i).first() for i in ids]


# =========================================================
# DELETE /{animal_id}
# =========================================================
@router.delete("/{animal_id}", status_code=status.HTTP_204_NO_CONTENT,
               summary="Delete an animal (and its POS product)",
               dependencies=CAN_DELETE_ANIMALS)
def delete_animal(animal_id: int, db: db_dependency):
    animal = db.get(Animal, animal_id)
    if not animal:
        raise HTTPException(status_code=404, detail="Animal not found.")
    if animal.status == AnimalStatusEnum.SOLD.value:
        raise HTTPException(status_code=400, detail="Cannot delete a sold animal.")
    # su código se queda en el historial de la bitácora
    if animal.status == AnimalStatusEnum.DECEASED.value:
        raise HTTPException(status_code=400, detail="No se borra un ejemplar que murió: su historial en la bitácora lo usa.")

    # Con ventas no se borra (sus tickets y cortes usan el producto gemelo):
    # se archiva, sin stock y fuera de la venta y del sitio
    if db.query(SaleDetail.id).filter(SaleDetail.product_id == animal.product_id).first():
        set_animal_stock(db, animal, 0, closing=False)
        animal.status = AnimalStatusEnum.ARCHIVED.value
        db.commit()
        return JSONResponse({"archived": True})

    product = db.get(Product, animal.product_id)
    db.delete(animal)
    if product:
        db.delete(product)  # cascade elimina su lote
    db.commit()

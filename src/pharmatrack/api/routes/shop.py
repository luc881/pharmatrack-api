"""Cuentas de cliente y pedidos del sitio público.

Dos routers:
  - /shop  → lo que consume el sitio público con el token del cliente
  - /orders → lo que consume el dashboard con permisos de staff

Un pedido es una SOLICITUD, no una venta: no toca stock, lotes ni corte de
caja. Cuando lo confirmas, registras la venta en el POS como siempre.
"""
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from fastapi import Depends, APIRouter, HTTPException, Request
from sqlalchemy import or_, and_
from sqlalchemy.orm import selectinload
from starlette import status
from starlette.concurrency import run_in_threadpool

from ...config import settings
from ...db.session import db_dependency
from ...models.animals.orm import Animal, Morph, Species, animal_has_morphs
from ...models.customers.orm import ORDER_STATUSES, Order, Customer, OrderItem
from ...models.customers.schemas import (
    OrderCreate,
    GoogleSignIn,
    CartValidate,
    OrderResponse,
    CustomerUpdate,
    CustomerBlock,
    CustomerSession,
    CustomerResponse,
    CheckoutSession,
    OrderAdminResponse,
    OrderStatusUpdate,
    ShippingRateRequest,
    ShippingLabelRequest,
    CartValidateResponse,
)
from ...models.products.orm import Product
from ...utils.animal_records import not_emptied
from ...utils import envia
from ...utils.email import send_order_emails, send_order_paid_email
from ...utils.google_auth import verify_google_id_token
from ...utils.mx_address import MX_STATES, format_address
from ...utils.mercadopago import (
    get_payment,
    valid_signature,
    create_preference,
    find_approved_payment,
)
from ...utils.logger import get_logger
from ...utils.pagination import paginate, PaginationParams, PaginatedResponse
from ...utils.permissions import CAN_READ_ORDERS, CAN_UPDATE_ORDERS
from ...utils.rate_limit import limiter, customer_key, shop_client_ip, trusted_shop_ip
from ...utils.security import create_customer_token, customer_dependency, DELETED_EMAIL_DOMAIN
from .animal_taxonomy import hidden_group_ids
from .settings import get_site_settings, get_email_ticket_template

logger = get_logger(__name__)

# Partes que componen el texto de `address`
ADDRESS_PARTS = ("street", "ext_number", "int_number", "neighborhood",
                 "zip_code", "city", "state", "address_notes")

router = APIRouter(prefix="/shop", tags=["Shop"])
orders_router = APIRouter(prefix="/orders", tags=["Orders"])


# =========================================================
# Login con Google
# =========================================================
@router.post("/auth/google", response_model=CustomerSession,
             summary="Public: iniciar sesion de cliente con Google")
# Llega desde el servidor del sitio (una IP para todos los clientes): el
# freno real es la verificación del token de Google
@limiter.limit("60/minute")
def sign_in_with_google(request: Request, body: GoogleSignIn, db: db_dependency):
    info = verify_google_id_token(body.id_token)

    customer = db.query(Customer).filter(Customer.email == info["email"]).first()
    if customer is None:
        customer = Customer(email=info["email"])
        db.add(customer)
    # El perfil de Google manda sobre el guardado (nombre/foto pueden cambiar);
    # telefono y direccion son del cliente y no se tocan aqui.
    customer.google_sub = info["sub"]
    customer.name = info["name"] or customer.name
    customer.avatar = info["picture"] or customer.avatar
    db.commit()
    db.refresh(customer)

    return {
        "access_token": create_customer_token(customer.id, customer.email),
        "customer": customer,
    }


def _current_customer(db, token_data: dict, lock: bool = False) -> Customer:
    customer = db.get(Customer, token_data["id"], with_for_update=lock)
    # Una cuenta eliminada conserva la fila (sus pedidos la referencian), pero
    # el token que quedara vivo ya no entra
    if customer is None or customer.email.endswith(DELETED_EMAIL_DOMAIN):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Invalid authentication")
    return customer


PERSONAL_FIELDS = ("name", "avatar", "phone", "address", "google_sub", "favorites", "cart",
                   *ADDRESS_PARTS)


# =========================================================
# Perfil, favoritos y carrito
# =========================================================
@router.get("/me", response_model=CustomerResponse, summary="Public: mi cuenta")
def read_me(db: db_dependency, token_data: customer_dependency):
    return _current_customer(db, token_data)


@router.put("/me", response_model=CustomerResponse, summary="Public: guardar mi cuenta")
def update_me(body: CustomerUpdate, db: db_dependency, token_data: customer_dependency):
    customer = _current_customer(db, token_data)
    # exclude_unset: el sitio manda solo lo que cambio (favoritos, carrito o perfil)
    changes = body.model_dump(exclude_unset=True)
    for field, value in changes.items():
        setattr(customer, field, value)

    # `address` es derivado: se recompone cuando cambia cualquier parte, para
    # que pedidos y correos (que copian ese texto) sigan cuadrando
    if any(field in changes for field in ADDRESS_PARTS):
        customer.address = format_address(
            {field: getattr(customer, field) for field in ADDRESS_PARTS}
        ) or None
    db.commit()
    db.refresh(customer)
    return customer


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT,
               summary="Public: eliminar mi cuenta y mis datos")
@limiter.limit("5/minute", key_func=customer_key)
def delete_me(request: Request, db: db_dependency, token_data: customer_dependency):
    customer = _current_customer(db, token_data, lock=True)
    # Borrar y volver a entrar con Google abre una cuenta nueva: un bloqueado
    # la usaría para quitarse el bloqueo. Lo pide por WhatsApp.
    if customer.blocked:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Para eliminar tu cuenta escríbenos por WhatsApp.",
        )
    orders = db.query(Order).filter(Order.customer_id == customer.id).all()
    if any(order.status in ("paid", "confirmed") for order in orders):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Tienes un pedido en curso. Cuando lo entreguemos podrás eliminar tu "
                   "cuenta; si lo necesitas antes, escríbenos por WhatsApp.",
        )
    # Los pedidos se conservan como registro de venta (folio, artículos, total),
    # ya sin nada que identifique a la persona
    day_ago = _now() - timedelta(hours=24)
    for order in orders:
        if order.status == "pending":
            order.status = "cancelled"
        order.contact_name = order.contact_phone = order.address = order.notes = None
        # La IP de las últimas 24 h se queda (ya sin dueño): sostiene el tope
        # por red, que si no se reiniciaba borrando la cuenta. A los 7 días la
        # borra _expire_stale_orders.
        if order.created_at < day_ago:
            order.client_ip = None
    for field in PERSONAL_FIELDS:
        setattr(customer, field, None)
    customer.email = f"cuenta-{customer.id}{DELETED_EMAIL_DOMAIN}"
    db.commit()
    logger.info("Cuenta de cliente %s eliminada a petición suya", customer.id)


@router.get("/mx-states", summary="Public: catalogo de estados de Mexico")
def list_mx_states():
    """Público y sin auth: el formulario de dirección lo usa para el selector."""
    return list(MX_STATES)


# =========================================================
# Precio del pedido: SIEMPRE del catalogo, nunca del cliente
# =========================================================
# Llaves del carrito del sitio: "pr-12" (producto), "m3-6" / "s7-u" (animal,
# con escala de precio o "u" de unidad suelta)
_ITEM_RE = re.compile(r"^(?:pr-(?P<product>\d+)|(?P<kind>[ms])(?P<id>\d+)-(?P<tier>\d+|u))$")


def _unavailable(title: str):
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"{title} ya no esta disponible.",
    )


def _resolve_product(db, product_id: int) -> dict:
    product = (
        db.query(Product)
        .filter(
            Product.id == product_id,
            Product.is_active.is_(True),
            Product.show_online.is_(True),
            Product.deleted_at.is_(None),
        )
        .first()
    )
    if product is None:
        raise _unavailable("Un producto del pedido")
    return {
        "title": product.title,
        "detail": None,
        "unit_price": product.price_retail,
        # granel: la cantidad son gramos y el precio es por gramo
        "unit": None if product.is_unit_sale else product.unit_name,
    }


def _listing_animals(db, species_id: int, morph_id: Optional[int]):
    """Ejemplares disponibles del listado, igual que agrupa el sitio:
    por morph, o los que no tienen morph cuando el listado es de especie.
    Solo los marcados para la tienda (los demás ni se piden ni dan precio)."""
    query = db.query(Animal).filter(
        Animal.species_id == species_id, Animal.status == "available",
        Animal.purpose == "sale", Animal.show_public.is_(True), not_emptied(),
    )
    if morph_id is not None:
        return query.join(animal_has_morphs).filter(
            animal_has_morphs.c.morph_id == morph_id
        ).all()
    return [a for a in query.all() if not a.morphs]


def _resolve_animal(db, kind: str, entity_id: int, tier: str) -> dict:
    morph = db.get(Morph, entity_id) if kind == "m" else None
    species = morph.species if morph else db.get(Species, entity_id)
    if species is None or (kind == "m" and morph is None):
        raise _unavailable("Un articulo del pedido")

    # Un grupo oculto no se puede pedir aunque alguien conserve la llave
    group_id = species.genus.group_id if species.genus else None
    if group_id is not None and group_id in hidden_group_ids(db):
        raise _unavailable("Un articulo del pedido")

    base = species.common_name or " ".join(
        filter(None, [species.genus.name if species.genus else None, species.name])
    )
    title = f"{base} {morph.name}" if morph else base

    if tier != "u":
        quantity = int(tier)
        match = next(
            (t for t in (species.price_tiers or []) if int(t.get("quantity", 0)) == quantity),
            None,
        )
        if match is None:
            raise _unavailable(title)
        return {
            "title": title,
            "detail": f"Paquete de {quantity}",
            "unit_price": Decimal(str(match["price"])),
            "unit": None,
        }

    animals = _listing_animals(db, species.id, morph.id if morph else None)
    if not animals:
        raise _unavailable(title)
    return {
        "title": title,
        "detail": None,
        # el sitio muestra "desde X"; el pedido se toma con ese mismo precio
        "unit_price": min(a.price for a in animals),
        "unit": None,
    }


def resolve_item(db, key: str) -> dict:
    match = _ITEM_RE.match(key)
    if not match:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail=f"Articulo desconocido: {key}")
    if match.group("product"):
        return _resolve_product(db, int(match.group("product")))
    return _resolve_animal(db, match.group("kind"), int(match.group("id")), match.group("tier"))


# =========================================================
# Stock: solo se valida al PAGAR (un pedido es una solicitud libre). El stock
# físico solo baja cuando registras la venta en el POS; aquí "apartado" =
# unidades comprometidas por pedidos con dinero/compromiso pero aún no
# registrados en el POS. Convención: marca el pedido "Completado" al registrar
# la venta para que su apartado se libere (si no, quedaría contado dos veces).
# =========================================================
RESERVING_STATUSES = ("paid", "confirmed")

# Al abrir el pago en línea, el pedido aparta su stock estos minutos. Si no
# paga a tiempo, la reserva caduca sola (se calcula al leer, sin cron) para no
# bloquear stock con un checkout abandonado.
CHECKOUT_HOLD_MINUTES = 15


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _tier_units(tier: str) -> int:
    """Unidades físicas por pieza pedida: 1 si es individual/cepa ('u'), o el
    tamaño del paquete (p. ej. 'paquete de 6' consume 6)."""
    return 1 if tier == "u" else int(tier)


def _pool_of(db, key: str):
    """(species_id, morph_id, unidades_por_pieza) del pool físico de una llave
    de animal. None si la llave no es de animal (p. ej. producto a granel)."""
    match = _ITEM_RE.match(key)
    if not match or match.group("product"):
        return None
    kind, entity_id, tier = match.group("kind"), int(match.group("id")), match.group("tier")
    if kind == "m":
        morph = db.get(Morph, entity_id)
        if morph is None:
            return None
        return (morph.species_id, entity_id, _tier_units(tier))
    return (entity_id, None, _tier_units(tier))


def _physical_units(db, species_id: int, morph_id: Optional[int]) -> int:
    return sum(int(a.stock or 0) for a in _listing_animals(db, species_id, morph_id))


def _reserved_units(db, species_id: int, morph_id: Optional[int],
                    exclude_order_id: Optional[int] = None) -> int:
    """Unidades del pool ya apartadas: por pedidos pagados/confirmados, o por
    pedidos pendientes que abrieron el pago hace menos de CHECKOUT_HOLD_MINUTES."""
    hold_cutoff = _now() - timedelta(minutes=CHECKOUT_HOLD_MINUTES)
    query = (
        db.query(OrderItem)
        .join(Order, OrderItem.order_id == Order.id)
        .filter(
            or_(
                Order.status.in_(RESERVING_STATUSES),
                and_(
                    Order.status == "pending",
                    Order.checkout_at.isnot(None),
                    Order.checkout_at > hold_cutoff,
                ),
            )
        )
    )
    if exclude_order_id is not None:
        query = query.filter(Order.id != exclude_order_id)
    total = 0
    for item in query:
        pool = _pool_of(db, item.item_key)
        if pool and pool[0] == species_id and pool[1] == morph_id:
            total += int(item.quantity) * pool[2]
    return total


def _available_units(db, species_id: int, morph_id: Optional[int],
                     exclude_order_id: Optional[int] = None) -> int:
    return _physical_units(db, species_id, morph_id) - _reserved_units(
        db, species_id, morph_id, exclude_order_id
    )


def check_stock(db, lines, exclude_order_id: Optional[int] = None) -> None:
    """`lines`: iterable de (key, qty). Lanza 409 si algún animal se pide por
    encima de lo disponible. Los productos no se topan aquí (los cubre resolve)."""
    needed: dict = {}
    for key, qty in lines:
        pool = _pool_of(db, key)
        if pool is None:
            continue
        species_id, morph_id, per = pool
        needed[(species_id, morph_id)] = needed.get((species_id, morph_id), 0) + int(qty) * per
    for (species_id, morph_id), want in needed.items():
        available = _available_units(db, species_id, morph_id, exclude_order_id)
        if want > available:
            morph = db.get(Morph, morph_id) if morph_id else None
            species = morph.species if morph else db.get(Species, species_id)
            base = (species.common_name if species else None) or " ".join(
                filter(None, [species.genus.name if species and species.genus else None,
                              species.name if species else None])
            )
            title = f"{base} {morph.name}" if morph else base
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(f"Solo quedan {available} disponibles de {title}."
                        if available > 0 else f"{title} ya no está disponible."),
            )


@router.post("/cart/validate", response_model=CartValidateResponse,
             summary="Public: revisar disponibilidad y precios del carrito")
@limiter.limit("30/minute", key_func=shop_client_ip)
def validate_cart(request: Request, body: CartValidate, db: db_dependency):
    # Con cierre por WhatsApp no hay tope: la cantidad se acuerda en el chat
    limit = get_site_settings(db)["checkout_mode"] == "online"
    out = []
    for line in body.items:
        try:
            resolved = resolve_item(db, line.key)
        except HTTPException:
            out.append({"key": line.key, "available": False})
            continue
        pool = _pool_of(db, line.key)
        max_qty = None
        if limit and pool is not None:
            species_id, morph_id, per = pool
            max_qty = max(_available_units(db, species_id, morph_id) // per, 0)
        out.append({
            "key": line.key,
            "available": True,
            "title": resolved["title"],
            "detail": resolved["detail"],
            "unit_price": float(resolved["unit_price"]),
            "unit": resolved["unit"],
            "max_qty": max_qty,
        })
    return {"items": out}


# =========================================================
# Pedidos del cliente
# =========================================================
@router.get("/orders", response_model=list[OrderResponse], summary="Public: mis pedidos")
def list_my_orders(db: db_dependency, token_data: customer_dependency):
    _expire_stale_orders(db, token_data["id"])
    return (
        db.query(Order)
        .options(selectinload(Order.items))
        .filter(Order.customer_id == token_data["id"])
        .order_by(Order.id.desc())
        .all()
    )


# Anti-spam de pedidos (por cliente, no por IP):
#  - tope de pedidos pendientes: mientras no atiendas los que tiene, no puede
#    seguir metiendo más (y el mensaje le explica qué hacer)
#  - pedido idéntico a uno pendiente = duplicado por confusión, se rechaza
#    diciéndole el folio que ya tiene
#  - tope diario de creación (cuenta también los cancelados): sin esto, el
#    bucle crear→cancelar→crear brincaría el tope de pendientes y cada
#    creación te manda un correo
#  - tope diario por red (IP del visitante, si el sitio la avaló): para quien
#    abre varias cuentas. Holgado a propósito: los celulares comparten IP
#  - un pendiente que nadie movió en PENDING_EXPIRE_DAYS se cancela solo, para
#    que el cliente no quede atorado en el tope de pendientes
MAX_PENDING_ORDERS = 3
MAX_ORDERS_PER_DAY = 10
MAX_ORDERS_PER_DAY_PER_IP = 20
PENDING_EXPIRE_DAYS = 14


IP_KEEP_DAYS = 7


def _expire_stale_orders(db, customer_id: int) -> None:
    """Sin cron: se revisa cuando el cliente abre sus pedidos o hace otro."""
    expired = (
        db.query(Order)
        .filter(Order.customer_id == customer_id, Order.status == "pending",
                Order.created_at < _now() - timedelta(days=PENDING_EXPIRE_DAYS))
        .update({"status": "cancelled"}, synchronize_session=False)
    )
    # La IP solo sostiene el tope por red de 24 h: a los 7 días se borra de
    # todos los pedidos (lo promete el aviso de privacidad)
    purged = (
        db.query(Order)
        .filter(Order.client_ip.isnot(None),
                Order.created_at < _now() - timedelta(days=IP_KEEP_DAYS))
        .update({"client_ip": None}, synchronize_session=False)
    )
    if expired or purged:
        db.commit()
    if expired:
        logger.info("Cliente %s: %s pedido(s) pendiente(s) caducaron", customer_id, expired)


def _reject_order_flood(db, customer_id: int, items, ip: Optional[str] = None) -> None:
    # created_at es naive-UTC en la BD (Postgres corre en UTC)
    since = _now() - timedelta(hours=24)
    too_many = HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Has hecho demasiados pedidos en las últimas 24 horas. "
               "Escríbenos por WhatsApp y te ayudamos directo.",
    )
    if ip and (db.query(Order).filter(Order.client_ip == ip, Order.created_at >= since).count()
               >= MAX_ORDERS_PER_DAY_PER_IP):
        raise too_many

    created_today = (
        db.query(Order)
        .filter(Order.customer_id == customer_id, Order.created_at >= since)
        .count()
    )
    if created_today >= MAX_ORDERS_PER_DAY:
        raise too_many

    pending = (
        db.query(Order)
        .options(selectinload(Order.items))
        .filter(Order.customer_id == customer_id, Order.status == "pending")
        .all()
    )
    wanted = sorted((line.key, float(line.qty)) for line in items)
    for existing in pending:
        if sorted((i.item_key, float(i.quantity)) for i in existing.items) == wanted:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Este pedido es idéntico a tu pedido {existing.code}, que sigue "
                       "pendiente. Puedes verlo en «Mis pedidos».",
            )
    if len(pending) >= MAX_PENDING_ORDERS:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Ya tienes {len(pending)} pedidos pendientes. Espera a que los "
                   "confirmemos (o escríbenos por WhatsApp) antes de hacer otro.",
        )


_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
          "septiembre", "octubre", "noviembre", "diciembre")


def _fecha_larga(iso: str) -> str:
    _y, m, d = map(int, iso.split("-"))
    return f"{d} de {_MESES[m - 1]}"


@router.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED,
             summary="Public: hacer un pedido")
@limiter.limit("5/minute", key_func=customer_key)
def create_order(request: Request, body: OrderCreate, db: db_dependency,
                 token_data: customer_dependency):
    # Con candado en la fila del cliente: dos envíos simultáneos del mismo
    # pedido (doble clic, reintento) se forman; el segundo ya ve al primero
    # en _reject_order_flood y no se duplica.
    _expire_stale_orders(db, token_data["id"])  # antes del candado: hace commit
    customer = _current_customer(db, token_data, lock=True)
    if customer.blocked:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tu cuenta no puede hacer pedidos por ahora. Escríbenos por WhatsApp.",
        )
    ip = trusted_shop_ip(request)
    _reject_order_flood(db, customer.id, body.items, ip)

    site = get_site_settings(db)
    if site["orders_paused"]:  # get_site_settings ya la apaga al llegar la fecha
        until = site["orders_resume_on"]
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{site['orders_pause_message'] or 'Pedidos en pausa'}. "
                   + (f"Volvemos a recibir pedidos el {_fecha_larga(until)}." if until
                      else "Por ahora no recibimos pedidos."),
        )

    if body.delivery_method == "shipping" and not site["shipping_enabled"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Por ahora solo entregamos en persona en CDMX.",
        )

    # Entrega personal: sin teléfono acabaríamos con un pago acreditado y
    # ninguna forma de contactar al cliente para entregarle
    phone = (body.contact_phone or customer.phone or "").strip()
    if body.delivery_method == "pickup" and len(re.sub(r"\D", "", phone)) < 10:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Necesitamos un teléfono (10 dígitos) para coordinar la entrega personal.",
        )
    # De paso se guarda en el perfil si no tenía, para no pedirlo cada vez
    if body.contact_phone and not customer.phone:
        customer.phone = body.contact_phone

    order = Order(
        # mismo formato que el code de animales; uuid evita colisiones sin ciclo de reintento
        code=f"PD-{uuid.uuid4().hex[:8].upper()}",
        customer_id=customer.id,
        status="pending",
        contact_name=body.contact_name or customer.name,
        contact_phone=body.contact_phone or customer.phone,
        address=body.address or customer.address,
        notes=body.notes,
        delivery_method=body.delivery_method,
        client_ip=ip,
    )

    total = Decimal("0")
    for line in body.items:
        resolved = resolve_item(db, line.key)
        quantity = Decimal(str(line.qty))
        order.items.append(OrderItem(
            item_key=line.key,
            title=resolved["title"],
            detail=resolved["detail"],
            quantity=quantity,
            unit=resolved["unit"],
            unit_price=resolved["unit_price"],
        ))
        total += quantity * resolved["unit_price"]

    order.total = total
    db.add(order)
    # El carrito se vacía en el servidor, no sólo en el navegador: con pago en
    # línea el cliente se va a Mercado Pago antes de que se sincronice, y al
    # volver el carrito guardado le resucitaba el pedido que ya hizo.
    customer.cart = []
    db.commit()
    db.refresh(order)

    # El correo nunca tumba el pedido: ya quedo guardado
    try:
        send_order_emails(order, customer, settings.order_notify_email,
                          get_email_ticket_template(db))
    except Exception as exc:  # noqa: BLE001
        logger.error("Order %s saved but email failed: %s", order.id, exc)

    return order


@router.post("/orders/{order_id}/checkout", response_model=CheckoutSession,
             summary="Public: pagar en linea un pedido de entrega personal")
@limiter.limit("10/minute", key_func=customer_key)
def start_checkout(request: Request, order_id: int, db: db_dependency,
                   token_data: customer_dependency):
    order = db.query(Order).filter(
        Order.id == order_id, Order.customer_id == token_data["id"]
    ).first()
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")
    if get_site_settings(db)["checkout_mode"] != "online":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="Por ahora los pedidos se cierran por WhatsApp: no hay pago en línea.")
    if order.status != "pending":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="Este pedido ya no está pendiente de pago.")
    if order.delivery_method != "pickup":
        # Con envío el total todavía no es final: se cobra por link de pago
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Los pedidos con envío se cobran una vez cotizado el envío; "
                   "te mandamos el link de pago por WhatsApp.",
        )

    # Barrera de stock en el momento del pago: aquí es donde entra dinero, así
    # que se valida contra lo disponible (físico − apartado por otros pedidos
    # pagados/confirmados o con un pago recién abierto; se excluye este pedido).
    check_stock(db, [(i.item_key, i.quantity) for i in order.items], exclude_order_id=order.id)

    # Aparta el stock mientras el cliente paga, para que otro no pague lo mismo.
    # ponytail: sin lock de fila; queda una ventana de milisegundos entre este
    # check y el commit (dos checkouts casi simultáneos). La cubre la red de
    # seguridad del webhook (_apply_payment avisa si al acreditar ya se sobrepasó).
    # Un solo apartado por pedido: reintentar el pago no lo renueva (si no, un
    # cliente podía bloquear el stock para siempre pidiendo checkout cada 14 min).
    if order.checkout_at is None:
        order.checkout_at = _now()
        db.commit()

    notification_url = f"{str(request.base_url).rstrip('/')}/api/v1/shop/payments/webhook"
    business = get_email_ticket_template(db)["business_name"]
    _preference_id, payment_url = create_preference(order, notification_url, business)
    return {"payment_url": payment_url}


def _apply_payment(db, order: Order, payment: dict) -> bool:
    """Acredita un pago ya verificado contra Mercado Pago. Devuelve si cambió
    algo. Mismas reglas para el webhook y para la reconciliación."""
    if not payment or payment.get("status") != "approved":
        return False

    # Candado + relectura: el webhook y sync-payment pueden llegar a la vez con
    # el mismo pago; el segundo espera y ya ve payment_id puesto (un solo correo).
    db.refresh(order, with_for_update=True)

    payment_id = str(payment.get("id") or "")
    if not payment_id or order.payment_id == payment_id:
        return False  # idempotente: el mismo aviso llega varias veces

    # Doble pago (dos checkouts abiertos, dos aprobados): se conserva el
    # primero y NO se manda otro correo; el segundo se reembolsa a mano.
    if order.payment_id:
        logger.error("DOBLE PAGO en el pedido %s: ya tenia %s y llego %s — reembolsar el segundo",
                     order.code, order.payment_id, payment_id)
        return False

    # El importe debe cubrir el pedido; si no, se registra y se revisa a mano
    paid = Decimal(str(payment.get("transaction_amount") or 0))
    if paid < order.total:
        logger.error("Pago %s de %s no cubre el pedido %s (%s)",
                     payment_id, paid, order.code, order.total)
        return False

    # Red de seguridad de la carrera: si al acreditar el pago el stock ya se
    # sobrepasó (dos pagaron casi a la vez), el dinero ya entró y NO se puede
    # rechazar. Se marca pagado igual y se avisa para revisar/reembolsar a mano.
    try:
        check_stock(db, [(i.item_key, i.quantity) for i in order.items],
                    exclude_order_id=order.id)
    except HTTPException:
        logger.error("SOBREVENTA en el pedido %s (payment %s): se cobró de más, "
                     "revisar/reembolsar a mano", order.code, payment_id)

    order.payment_id = payment_id
    order.paid_at = _now()
    if order.status in ("pending", "cancelled"):
        order.status = "paid"
    db.commit()
    logger.info("Pedido %s pagado (payment %s)", order.code, payment_id)

    try:
        send_order_paid_email(order, order.customer, settings.order_notify_email,
                              get_email_ticket_template(db))
    except Exception as exc:  # noqa: BLE001
        logger.error("Order %s paid but email failed: %s", order.code, exc)
    return True


@router.post("/orders/{order_id}/sync-payment", response_model=OrderResponse,
             summary="Public: reconciliar el pago de un pedido")
@limiter.limit("20/minute", key_func=customer_key)
def sync_order_payment(request: Request, order_id: int, db: db_dependency,
                       token_data: customer_dependency):
    """Lo llama el sitio al volver de Mercado Pago. Red de seguridad por si el
    webhook no llegó: le pregunta a Mercado Pago si hay un pago aprobado para
    este pedido. Los parametros que trae el navegador no se usan para nada."""
    order = db.query(Order).filter(
        Order.id == order_id, Order.customer_id == token_data["id"]
    ).first()
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")

    if order.payment_id is None and order.code:
        payment = find_approved_payment(order.code)
        if payment:
            _apply_payment(db, order, payment)
            db.refresh(order)
    return order


@router.post("/payments/webhook", summary="Mercado Pago: aviso de pago",
             status_code=status.HTTP_200_OK)
@limiter.limit("120/minute")
async def mercadopago_webhook(request: Request, db: db_dependency):
    """Público y sin auth (lo llama Mercado Pago). No confía en el cuerpo:
    solo toma el id del pago y lo consulta con nuestro token."""
    # Cuerpo tolerante: un JSON inválido no debe responder 500 (Mercado Pago
    # reintentaría en bucle un mensaje que nunca va a mejorar)
    try:
        body = await request.json() if await request.body() else {}
    except Exception:  # noqa: BLE001
        body = {}
    payment_id = (
        str((body.get("data") or {}).get("id") or "")
        or request.query_params.get("data.id")
        or request.query_params.get("id")
        or ""
    )
    # Siempre 200: si respondemos error, Mercado Pago reintenta en bucle.
    # Los ids de pago de Mercado Pago son números: otra cosa no se consulta
    # (va dentro de la ruta de su API)
    if not (payment_id.isascii() and payment_id.isdigit()) or len(payment_id) > 20:
        return {"received": True}

    # Filtro previo: descarta ruido sin gastar una llamada a Mercado Pago.
    # No es lo que da la seguridad — eso lo hace la consulta de abajo.
    if not valid_signature(
        request.headers.get("x-signature", ""),
        request.headers.get("x-request-id", ""),
        payment_id,
    ):
        logger.warning("Webhook con firma inválida para el pago %s", payment_id)
        return {"received": True}

    # La consulta a Mercado Pago y la BD son bloqueantes: fuera del event loop
    await run_in_threadpool(_process_webhook_payment, db, payment_id)
    return {"received": True}


def _process_webhook_payment(db, payment_id: str) -> None:
    payment = get_payment(payment_id)
    if not payment:
        return
    # el id de la consulta manda sobre el del cuerpo
    payment.setdefault("id", payment_id)

    order = db.query(Order).filter(
        Order.code == payment.get("external_reference")
    ).first()
    if order is None:
        logger.warning("Pago %s aprobado sin pedido: ref=%s",
                       payment_id, payment.get("external_reference"))
        return

    _apply_payment(db, order, payment)


@router.get("/orders/{order_id}/tracking", summary="Public: rastreo de mi pedido")
@limiter.limit("20/minute", key_func=customer_key)
def track_my_order(request: Request, order_id: int, db: db_dependency,
                   token_data: customer_dependency):
    order = db.query(Order).filter(
        Order.id == order_id, Order.customer_id == token_data["id"]
    ).first()
    if order is None or not order.tracking_number:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")
    try:
        tracking = envia.track(order.tracking_number)
    except HTTPException:
        # La paquetería no responde: el sitio enseña el enlace directo
        tracking = {"status": None, "status_label": None, "estimated_delivery": None, "events": []}
    return {
        "carrier": order.shipping_carrier,
        "tracking_number": order.tracking_number,
        "tracking_url": order.tracking_url,
        **tracking,
    }


@router.delete("/orders/{order_id}", response_model=OrderResponse,
               summary="Public: cancelar mi pedido pendiente")
@limiter.limit("10/minute", key_func=customer_key)
def cancel_my_order(request: Request, order_id: int, db: db_dependency,
                    token_data: customer_dependency):
    # Sólo el dueño y sólo pendientes: un pedido confirmado ya se está
    # preparando — eso se habla por WhatsApp, no con un botón.
    order = db.query(Order).filter(
        Order.id == order_id, Order.customer_id == token_data["id"]
    ).first()
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")
    if order.status != "pending":
        detail = ("Este pedido ya está pagado; escríbenos por WhatsApp y lo resolvemos."
                  if order.status == "paid" else
                  "Este pedido ya fue confirmado; escríbenos por WhatsApp para cambiarlo.")
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)
    order.status = "cancelled"
    db.commit()
    db.refresh(order)
    return order


# =========================================================
# Pedidos en el dashboard
# =========================================================
def _admin_payload(order: Order) -> dict:
    return {
        **OrderResponse.model_validate(order).model_dump(),
        "customer_id": order.customer_id,
        "customer_blocked": bool(order.customer and order.customer.blocked),
        "customer_email": order.customer.email if order.customer else None,
        "customer_name": order.customer.name if order.customer else None,
        "shipping_service": order.shipping_service,
        "label_url": order.label_url,
        "shipping_cost": float(order.shipping_cost) if order.shipping_cost is not None else None,
        "customer_address": (
            {part: getattr(order.customer, part) for part in ADDRESS_PARTS}
            if order.customer else None
        ),
    }


@orders_router.get("", response_model=PaginatedResponse[OrderAdminResponse],
                   dependencies=CAN_READ_ORDERS, summary="Listar pedidos del sitio")
def list_orders(db: db_dependency, order_status: Optional[str] = None,
                pagination: PaginationParams = Depends()):
    query = (
        db.query(Order)
        .options(selectinload(Order.items), selectinload(Order.customer))
        .order_by(Order.id.desc())
    )
    if order_status:
        query = query.filter(Order.status == order_status)
    page = paginate(query, pagination)
    page["data"] = [_admin_payload(order) for order in page["data"]]
    return page


@orders_router.get("/{order_id}", response_model=OrderAdminResponse,
                   dependencies=CAN_READ_ORDERS, summary="Detalle de un pedido")
def get_order(order_id: int, db: db_dependency):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")
    return _admin_payload(order)


@orders_router.put("/{order_id}", response_model=OrderAdminResponse,
                   dependencies=CAN_UPDATE_ORDERS, summary="Cambiar el estado de un pedido")
def update_order_status(order_id: int, body: OrderStatusUpdate, db: db_dependency):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")
    if body.status not in ORDER_STATUSES:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="Estado invalido.")
    # "Pagado" lo acredita únicamente un pago verificado (webhook o
    # reconciliación); marcarlo a mano diría que hay dinero que no existe
    if body.status == "paid" and not order.payment_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Pagado lo asigna el pago en línea. Si te pagaron por otro medio, "
                   "usa Confirmado.",
        )
    order.status = body.status
    db.commit()
    db.refresh(order)
    return _admin_payload(order)


# =========================================================
# Guías de envío (Envia.com) — herramienta interna del dashboard
# =========================================================
@orders_router.put("/customers/{customer_id}/block", dependencies=CAN_UPDATE_ORDERS,
                   summary="Bloquear o desbloquear a un cliente para hacer pedidos")
def block_customer(customer_id: int, body: CustomerBlock, db: db_dependency):
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer not found.")
    customer.blocked = body.blocked
    db.commit()
    logger.info("Cliente %s %s", customer.id, "bloqueado" if body.blocked else "desbloqueado")
    return {"customer_id": customer.id, "blocked": customer.blocked}


def _order_or_404(db, order_id: int, lock: bool = False) -> Order:
    order = db.get(Order, order_id, with_for_update=lock)
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found.")
    return order


@orders_router.post("/{order_id}/shipping/rates", dependencies=CAN_UPDATE_ORDERS,
                    summary="Cotizar el envío de un pedido con todas las paqueterías")
def quote_order_shipping(order_id: int, body: ShippingRateRequest, db: db_dependency):
    _order_or_404(db, order_id)
    return {"rates": envia.rates(body.destination.model_dump(), body.package.model_dump())}


@orders_router.post("/{order_id}/shipping/label", response_model=OrderAdminResponse,
                    dependencies=CAN_UPDATE_ORDERS,
                    summary="Generar la guía de un pedido (se cobra a la cuenta de Envia.com)")
def create_order_label(order_id: int, body: ShippingLabelRequest, db: db_dependency):
    # Candado en el pedido: dos clics en «Generar guía» no compran dos guías
    order = _order_or_404(db, order_id, lock=True)
    if order.tracking_number:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Este pedido ya tiene la guía {order.tracking_number}.",
        )
    if order.status == "cancelled":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="El pedido está cancelado.")

    label = envia.generate(body.destination.model_dump(), body.package.model_dump(),
                           body.carrier, body.service)
    # La guía ya se cobró: si guardar fallara, que al menos quede en el log
    logger.info("Guía generada para el pedido %s: %s", order.code, label)

    order.shipping_carrier = label["carrier"]
    order.shipping_service = label["service"]
    order.tracking_number = label["tracking_number"]
    order.tracking_url = label["tracking_url"]
    order.label_url = label["label_url"]
    order.shipping_cost = Decimal(str(label["cost"])) if label["cost"] is not None else None
    db.commit()
    db.refresh(order)
    return _admin_payload(order)

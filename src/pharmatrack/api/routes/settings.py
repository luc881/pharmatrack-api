import json
from datetime import date

from fastapi import APIRouter, HTTPException
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, EmailStr, Field, field_validator
from starlette import status

from ...db.session import db_dependency
from ...models.app_settings.orm import AppSetting
from ...config import settings
from ...utils.email import send_test_email, send_sample_order_emails
from ...utils.permissions import CAN_READ_SALES, CAN_UPDATE_SALES, CAN_UPDATE_SETTINGS
from ...utils.security import user_dependency
from ...utils.mx_day import mx_today

router = APIRouter(prefix="/settings", tags=["settings"])

# Datos del negocio + plantilla de los correos (pantalla «Datos del negocio»).
# Lo guardado sobreescribe estos defaults. Los defaults son los de Opuntia Den
# para que su instalacion no cambie; otra instalacion los llena al montarse
# (el dashboard avisa mientras no se hayan guardado: "saved": false).
EMAIL_TICKET_DEFAULTS = {
    "business_name": "Opuntia Den",
    # Encabezado y pie del ticket impreso, PDF de venta y bitacora
    "tagline": "Criadero · CDMX · Entregas a convenir",
    "website": "opuntiaden.com",
    "instagram": "@opuntia_den",
    "phone": "56 2157 8388",
    "contact_email": "opuntiaden@gmail.com",
    # Logo en blanco y negro para la termica; vacio = sin logo
    "ticket_logo_url": "/brand/ticket/ticket-logo.svg",
    # A donde lleva el QR del ticket; vacio = sin QR
    "ticket_qr_url": "https://opuntiaden.com/links?src=ticket",
    "folio_prefix": "OD",
    "intro_message": "",
    "footer_message": "Gracias por su compra.",
    # Logo y color de marca de TODOS los correos. El logo debe ser una URL
    # publica: los clientes de correo no pueden leer archivos del servidor.
    "logo_url": "https://www.opuntiaden.com/brand/assets/logo/sello-claro-480.png",  # 480px, ~28 KB
    "accent_color": "#A8455C",
    # Textos de los correos de pedido (el resumen y los datos van aparte)
    "order_intro_pickup": (
        "Recibimos tu pedido de entrega personal en CDMX. En cuanto se acredite "
        "tu pago te escribimos por WhatsApp para acordar la entrega."
    ),
    "order_intro_shipping": (
        "Recibimos tu pedido. Te confirmamos disponibilidad, envio y total en "
        "breve; todavia no se cobra nada."
    ),
    "paid_intro": (
        "Listo! Recibimos tu pago. Te escribimos por WhatsApp para acordar el "
        "punto y la hora de entrega."
    ),
}


def get_email_ticket_template(db) -> dict:
    row = db.query(AppSetting).filter(AppSetting.key == "email_ticket").first()
    stored = json.loads(row.value) if row else {}
    return {**EMAIL_TICKET_DEFAULTS, **stored}


_D = EMAIL_TICKET_DEFAULTS


class EmailTicketTemplate(BaseModel):
    business_name: str = Field(_D["business_name"], max_length=80)
    tagline: str = Field(_D["tagline"], max_length=120)
    website: str = Field(_D["website"], max_length=120)
    instagram: str = Field(_D["instagram"], max_length=60)
    phone: str = Field(_D["phone"], max_length=40)
    contact_email: str = Field(_D["contact_email"], max_length=120)
    # Logo del ticket impreso: URL o ruta del dashboard (/brand/...)
    ticket_logo_url: str = Field(_D["ticket_logo_url"], max_length=500, pattern=r"^(https?://|/[^/]|$)")
    ticket_qr_url: str = Field(_D["ticket_qr_url"], max_length=500, pattern=r"^(https?://|$)")
    folio_prefix: str = Field(_D["folio_prefix"], pattern=r"^[A-Za-z0-9]{0,6}$")
    intro_message: str = Field("", max_length=1000)
    footer_message: str = Field(_D["footer_message"], max_length=300)
    # El logo de los correos lo carga el cliente de correo: URL pública
    logo_url: str = Field(_D["logo_url"], max_length=500, pattern=r"^(https?://|$)")
    accent_color: str = Field(_D["accent_color"], pattern=r"^#[0-9A-Fa-f]{6}$")
    order_intro_pickup: str = Field(_D["order_intro_pickup"], max_length=1000)
    order_intro_shipping: str = Field(_D["order_intro_shipping"], max_length=1000)
    paid_intro: str = Field(_D["paid_intro"], max_length=1000)


# Cualquier usuario con sesion: el ticket, los PDF y la bitacora imprimen
# estos datos, no solo quien ve ventas
@router.get("/email-ticket", summary="Datos del negocio y plantilla de los correos")
def read_email_ticket(db: db_dependency, _user: user_dependency):
    saved = db.query(AppSetting).filter(AppSetting.key == "email_ticket").first() is not None
    return {**get_email_ticket_template(db), "saved": saved}


# Va a los correos de todos los clientes: lo cambia quien administra el
# negocio (settings.update), igual que /site y /link-pages, no cualquier cajero
@router.put("/email-ticket", dependencies=CAN_UPDATE_SETTINGS,
            summary="Guardar plantilla del correo de ticket")
def update_email_ticket(body: EmailTicketTemplate, db: db_dependency):
    if not body.business_name.strip():
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="El nombre del negocio no puede quedar vacio.")
    row = db.query(AppSetting).filter(AppSetting.key == "email_ticket").first()
    if not row:
        row = AppSetting(key="email_ticket", value="{}")
        db.add(row)
    row.value = json.dumps(body.model_dump())
    db.commit()
    return {**get_email_ticket_template(db), "saved": True}


# =========================================================
# Impresora de tickets (por usuario)
# =========================================================
# Rollo y ajuste horizontal de la termica de cada cuenta; vive en app_settings
# con una clave por usuario para no migrar la tabla users.
class TicketPrintSettings(BaseModel):
    width: Literal[58, 80] = 80
    offset: float = Field(0, ge=-8, le=8, description="Ajuste horizontal en mm")
    # el contenido se imprime a este % para dejar margen en el papel (cabezales
    # que imprimen pálido en la orilla); None = el del dashboard para ese rollo
    scale: Optional[int] = Field(None, ge=50, le=100, description="Tamaño del contenido en %")


def _ticket_print_key(user: dict) -> str:
    return f"ticket_print:{user['id']}"


@router.get("/ticket-print", dependencies=CAN_READ_SALES,
            summary="Rollo y ajuste de la impresora de tickets del usuario")
def read_ticket_print(db: db_dependency, user: user_dependency):
    row = db.get(AppSetting, _ticket_print_key(user))
    if not row:
        return {**TicketPrintSettings().model_dump(), "saved": False}
    return {**TicketPrintSettings(**json.loads(row.value)).model_dump(), "saved": True}


@router.put("/ticket-print", dependencies=CAN_READ_SALES,
            summary="Guardar rollo y ajuste de la impresora de tickets del usuario")
def update_ticket_print(body: TicketPrintSettings, db: db_dependency, user: user_dependency):
    body.offset = round(body.offset, 1)
    row = db.get(AppSetting, _ticket_print_key(user))
    if not row:
        row = AppSetting(key=_ticket_print_key(user), value="{}")
        db.add(row)
    row.value = json.dumps(body.model_dump())
    db.commit()
    return {**body.model_dump(), "saved": True}


class TestEmailRequest(BaseModel):
    to: Optional[EmailStr] = None
    # "simple" = prueba minima; "order"/"paid" = los correos reales del pedido
    kind: Literal["simple", "order", "paid"] = "simple"


@router.post("/test-email", dependencies=CAN_UPDATE_SALES,
             summary="Mandar un correo de prueba y ver el error si falla")
def test_email(body: TestEmailRequest, db: db_dependency):
    """Devuelve el error real de Resend en lugar de tragarselo en un log.

    Sin `to` usa ORDER_NOTIFY_EMAIL: es el buzon del negocio y el que de
    verdad interesa probar."""
    to = body.to or settings.order_notify_email.strip()
    if not to:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No hay a donde mandar: falta ORDER_NOTIFY_EMAIL en el servidor.",
        )
    if body.kind == "simple":
        return send_test_email(to)
    return send_sample_order_emails(to, body.kind, get_email_ticket_template(db))


# =========================================================
# Ajustes del sitio publico
# =========================================================
# Media del sitio publico. Cloudinary es la unica fuente: estos defaults son
# las versiones sembradas, no archivos del repo (ver docs/superpowers/specs/
# 2026-08-18-site-media-design.md). Agregar un slot aqui es un cambio de
# diseno del sitio, por eso no hay slots dinamicos.
SITE_MEDIA_DEFAULTS = {
    "hero_video_mp4": "https://res.cloudinary.com/dnxavfqhj/video/upload/v1787115691/pukyu6z7wfkpqaifzmor.mp4",
    "hero_video_webm": "https://res.cloudinary.com/dnxavfqhj/video/upload/v1787115692/jjzcsbb3u6nccqmydh9z.webm",
    "hero_poster": "https://res.cloudinary.com/dnxavfqhj/image/upload/v1787115694/bbrlmcwkgjngvme9thzu.jpg",
    "moss_tall": "https://res.cloudinary.com/dnxavfqhj/image/upload/v1787115695/bfqjr7t2tu5vrl0mdkhr.jpg",
    "moss_wide": "https://res.cloudinary.com/dnxavfqhj/image/upload/v1787115697/no2ujblgtav0rjemgpix.jpg",
    "leaf_litter": "https://res.cloudinary.com/dnxavfqhj/image/upload/v1787115698/rmkknlujheewmo2isf8l.jpg",
    "terrarium": "https://res.cloudinary.com/dnxavfqhj/image/upload/v1787115699/acknugtzwqg7iecawvbu.jpg",
    "isopod_zebra": "https://res.cloudinary.com/dnxavfqhj/image/upload/v1787115701/gjcseewc5tclvmflhkpt.png",
    "isopod_cubaris": "https://res.cloudinary.com/dnxavfqhj/image/upload/v1787115702/ko1qxvsltrlgb2d6ltjd.png",
}

# Cinta de novedades que corre en el sitio (antes del pie y en la seccion de
# suscripcion). Frases que no caducan; las de temporada se ponen desde el
# dashboard. Lista vacia = sin cinta.
SITE_TICKER_DEFAULTS = [
    "Entrega en persona en CDMX",
    "Coordinamos por WhatsApp",
    "Apartas con el 50%",
]

SITE_DEFAULTS = {
    "show_category_browse": True,  # seccion "Explora por grupo" en la home
    # Apagado: el sitio solo ofrece entrega personal en CDMX y la API rechaza
    # pedidos con envio (ver create_order en routes/shop.py)
    "shipping_enabled": True,
    # Cómo se cierran los pedidos de la tienda: "whatsapp" (sin cobro en el
    # sitio ni existencias exactas publicadas) u "online" (Mercado Pago para
    # entrega en CDMX; el sitio muestra y limita por existencias)
    "checkout_mode": "whatsapp",
    # Campo «Código de promoción» en el carrito. Apagado: no hay códigos y un
    # campo que nunca funciona manda a la gente a buscar uno que no existe
    "promo_codes_enabled": False,
    # Pausa de pedidos (vacaciones, fiestas): el sitio se ve pero no recibe
    # pedidos (create_order en routes/shop.py). orders_resume_on AAAA-MM-DD:
    # ese día, hora de México, se apaga sola (get_site_settings); "" = hasta
    # apagarla. Los pedidos que ya estaban se quedan como están.
    "orders_paused": False,
    "orders_resume_on": "",
    "orders_pause_message": "",
    "media": SITE_MEDIA_DEFAULTS,
    "ticker": SITE_TICKER_DEFAULTS,
}


def get_site_settings(db) -> dict:
    row = db.query(AppSetting).filter(AppSetting.key == "site").first()
    stored = json.loads(row.value) if row else {}
    # media se mezcla aparte: un slot guardado no debe esconder los defaults
    # de los otros ocho.
    media = {**SITE_MEDIA_DEFAULTS, **stored.get("media", {})}
    site = {**SITE_DEFAULTS, **stored, "media": media}
    # Llegó la fecha de regreso: la pausa se lee apagada (el dashboard ve el
    # interruptor apagado). La fila se corrige en el siguiente PUT; escribir
    # aquí haría commit a media transacción de quien la lee.
    if site["orders_paused"] and site["orders_resume_on"] and mx_today().isoformat() >= site["orders_resume_on"]:
        site["orders_paused"] = False
    return site


class SiteMedia(BaseModel):
    hero_video_mp4: Optional[str] = None
    hero_video_webm: Optional[str] = None
    hero_poster: Optional[str] = None
    moss_tall: Optional[str] = None
    moss_wide: Optional[str] = None
    leaf_litter: Optional[str] = None
    terrarium: Optional[str] = None
    isopod_zebra: Optional[str] = None
    isopod_cubaris: Optional[str] = None


class SiteSettings(BaseModel):
    # Todos opcionales: el PUT es parcial y solo escribe lo que llega.
    # Sin esto, Pydantic rellenaba los ausentes con su default y los persistia,
    # asi que tocar un ajuste reseteaba los demas.
    show_category_browse: Optional[bool] = None
    shipping_enabled: Optional[bool] = None
    checkout_mode: Optional[Literal["whatsapp", "online"]] = None
    promo_codes_enabled: Optional[bool] = None
    orders_paused: Optional[bool] = None
    orders_resume_on: Optional[str] = None  # "" quita la fecha
    orders_pause_message: Optional[str] = Field(None, max_length=120)
    media: Optional[SiteMedia] = None
    # hasta 8 frases de 80 caracteres; las vacias se descartan al guardar
    ticker: Optional[list[Annotated[str, Field(max_length=80)]]] = Field(None, max_length=8)

    @field_validator("orders_resume_on")
    @classmethod
    def _fecha(cls, v):
        # AAAA-MM-DD real o 422 ("" quita la fecha)
        if v and (len(v) != 10 or not date.fromisoformat(v)):
            raise ValueError("Fecha AAAA-MM-DD")
        return v


# Lectura publica (sin auth): el sitio la consulta para armar la home
@router.get("/site", summary="Ajustes publicos del sitio")
def read_site_settings(db: db_dependency):
    return get_site_settings(db)


@router.put("/site", dependencies=CAN_UPDATE_SETTINGS,
            summary="Guardar ajustes del sitio")
def update_site_settings(body: SiteSettings, db: db_dependency):
    row = db.query(AppSetting).filter(AppSetting.key == "site").first()
    if not row:
        row = AppSetting(key="site", value="{}")
        db.add(row)

    stored = json.loads(row.value)
    # pausa vencida: se guarda apagada para que un PUT de otro campo no la reviva
    stored["orders_paused"] = get_site_settings(db)["orders_paused"]
    # exclude_unset=True filtra campos ausentes, pero no un null explícito.
    # Si el cliente manda {"shipping_enabled": null}, Pydantic lo persiste.
    # Filtramos también los None: "null" significa "no cambiar", no "escribir null".
    patch = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}

    # media se mezcla un nivel mas adentro: mandar un slot no borra los otros
    if "media" in patch:
        patch["media"] = {
            **stored.get("media", {}),
            **{k: v for k, v in patch["media"].items() if v is not None},
        }

    if "ticker" in patch:
        patch["ticker"] = [t.strip() for t in patch["ticker"] if t.strip()]

    merged = {**SITE_DEFAULTS, **stored, **patch}
    if merged["orders_paused"] and merged["orders_resume_on"] and merged["orders_resume_on"] <= mx_today().isoformat():
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="La fecha de regreso ya pasó: elige una fecha a partir de mañana.")

    row.value = json.dumps({**stored, **patch})
    db.commit()
    return get_site_settings(db)


# =========================================================
# Pagina tipo linktree /links (bio de IG, QR del ticket, tarjetas)
# =========================================================
# Un solo blob (app_settings key="link_pages") que el dashboard guarda
# completo. Los defaults son el contenido con el que se publicaron; el sitio
# guarda una copia por si el API no responde.
LINK_PAGES_DEFAULTS = {
    "events": [
        {
            "title": "Animalia Otoño CDMX 2026",
            "place": "Centro de Convenciones Tlatelolco, CDMX",
            "date": "2026-11-21",
            "time": "",
            "ends": "",
            "url": "",
            "url_label": "Más información",
        }
    ],
    "pages": {
        "links": {
            "label": "Criadero · CDMX",
            "title": "Historia natural",
            "lead": "Isópodos, colémbolos, fásmidos y bioactivo. Entregas a convenir.",
            "footer": "CDMX · Entregas a convenir",
            "buttons": [
                {"label": "Ver catálogo", "url": "/catalogo", "primary": True},
                {"label": "Escríbenos por WhatsApp", "url": "https://wa.me/525562292037", "primary": False},
                {"label": "Instagram · @opuntia_den", "url": "https://www.instagram.com/opuntia_den/", "primary": False},
                {"label": "Sitio web", "url": "/", "primary": False},
            ],
        },
    },
}

# Solo rutas del sitio, http(s), tel: y mailto:. Bloquea javascript: y
# similares: estas URLs terminan como href en una pagina publica.
URL_PATTERN = r"^(/[^/]|/$|https?://|tel:|mailto:)"
DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"


class LinkButton(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    url: str = Field(pattern=URL_PATTERN, max_length=500)
    primary: bool = False


class LinkEvent(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    place: str = Field("", max_length=160)
    date: str = Field(pattern=DATE_PATTERN)
    time: str = Field("", pattern=r"^(\d{2}:\d{2})?$")
    ends: str = Field("", pattern=rf"{DATE_PATTERN}|^$")
    url: str = Field("", pattern=rf"{URL_PATTERN}|^$", max_length=500)
    url_label: str = Field("Más información", max_length=60)


class LinkPage(BaseModel):
    label: str = Field("", max_length=80)
    title: str = Field(min_length=1, max_length=120)
    lead: str = Field("", max_length=400)
    footer: str = Field("", max_length=160)
    buttons: list[LinkButton] = Field(default_factory=list, max_length=12)


class LinkPages(BaseModel):
    events: list[LinkEvent] = Field(default_factory=list, max_length=20)
    # las guías de /links salen de las fichas publicadas; un "guides" de un
    # dashboard viejo se ignora (BaseModel descarta campos de más)
    # dict[str]: un dashboard viejo todavia manda "gracias"; se descarta al guardar
    pages: dict[str, LinkPage]


def get_link_pages(db) -> dict:
    row = db.query(AppSetting).filter(AppSetting.key == "link_pages").first()
    if not row:
        return LINK_PAGES_DEFAULTS
    data = json.loads(row.value)
    # /gracias ya no existe: lo guardado antes la trae y aqui se quita
    data["pages"] = {"links": data["pages"]["links"]}
    # tampoco la lista de guias a mano: /links las arma con las fichas
    data.pop("guides", None)
    return data


# Lectura publica (sin auth): el sitio la consulta para /links
@router.get("/link-pages", summary="Contenido de /links")
def read_link_pages(db: db_dependency):
    return get_link_pages(db)


@router.put("/link-pages", dependencies=CAN_UPDATE_SETTINGS,
            summary="Guardar contenido de /links")
def update_link_pages(body: LinkPages, db: db_dependency):
    if "links" not in body.pages:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="Falta la pagina links.")
    body.pages = {"links": body.pages["links"]}
    row = db.query(AppSetting).filter(AppSetting.key == "link_pages").first()
    if not row:
        row = AppSetting(key="link_pages", value="{}")
        db.add(row)
    row.value = json.dumps(body.model_dump(), ensure_ascii=False)
    db.commit()
    return get_link_pages(db)

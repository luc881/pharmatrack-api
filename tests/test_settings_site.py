"""Ajustes del sitio publico: el PUT es parcial, no reemplaza el blob."""
import pytest
from datetime import timedelta
from passlib.context import CryptContext
from pharmatrack.utils.security import create_jwt_token
from .utils import client

bcrypt_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


@pytest.fixture
def role_without_settings_update(db_session, make_permission):
    """Rol con todos los permisos del seed EXCEPTO settings.update."""
    from pharmatrack.models.roles.orm import Role
    from pharmatrack.seeds.seed_permissions import PERMISSIONS

    role = Role(name="limited_user")
    # Agregar todos los permisos MENOS settings.update
    perms_to_add = [name for name in PERMISSIONS if name != "settings.update"]
    role.permissions.extend(make_permission(name) for name in perms_to_add)

    db_session.add(role)
    db_session.commit()
    db_session.refresh(role)
    return role


@pytest.fixture
def user_without_settings_update(db_session, role_without_settings_update, test_branch):
    """Usuario con rol que no tiene settings.update."""
    from pharmatrack.models.users.orm import User

    user_data = {
        "name": "limited",
        "surname": "user",
        "email": "limited@example.com",
        "password": bcrypt_context.hash("secureMpassword123"),
        "avatar": "http://example.com/avatar.jpg",
        "phone": "3333333333",
        "type_document": "INE",
        "n_document": "DEF654321",
        "gender": "F",
        "role_id": role_without_settings_update.id,
        "branch_id": test_branch.id
    }
    user = User(**user_data)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def auth_headers_without_settings_update(user_without_settings_update):
    """Auth headers para usuario sin settings.update."""
    token = create_jwt_token(
        username=user_without_settings_update.email,
        user_id=user_without_settings_update.id,
        role=user_without_settings_update.role.name,
        expires_delta=timedelta(minutes=30)
    )
    return {"Authorization": f"Bearer {token}"}


def test_put_parcial_no_pisa_los_otros_campos(auth_headers):
    # apaga envios
    res = client.put("/api/v1/settings/site",
                     json={"shipping_enabled": False}, headers=auth_headers)
    assert res.status_code == 200, res.text
    assert res.json()["shipping_enabled"] is False

    # toca OTRO campo: los envios deben seguir apagados
    res = client.put("/api/v1/settings/site",
                     json={"show_category_browse": False}, headers=auth_headers)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["show_category_browse"] is False
    assert body["shipping_enabled"] is False, "el PUT parcial piso shipping_enabled"

    # y la lectura publica coincide
    assert client.get("/api/v1/settings/site").json()["shipping_enabled"] is False


def test_put_null_explicito_no_cambia_el_valor(auth_headers):
    # establece shipping como False
    res = client.put("/api/v1/settings/site",
                     json={"shipping_enabled": False}, headers=auth_headers)
    assert res.status_code == 200, res.text
    assert res.json()["shipping_enabled"] is False

    # manda null explicito: no debe cambiar el valor
    res = client.put("/api/v1/settings/site",
                     json={"shipping_enabled": None}, headers=auth_headers)
    assert res.status_code == 200, res.text
    body = res.json()
    # Debe seguir siendo False, no None
    assert body["shipping_enabled"] is False, "null explicito no debe cambiar el valor"
    assert isinstance(body["shipping_enabled"], bool), "el valor debe seguir siendo booleano"


def test_media_trae_los_nueve_slots_por_defecto():
    media = client.get("/api/v1/settings/site").json()["media"]
    assert set(media) == {
        "hero_video_mp4", "hero_video_webm", "hero_poster",
        "moss_tall", "moss_wide", "leaf_litter",
        "terrarium", "isopod_zebra", "isopod_cubaris",
    }
    assert all(url.startswith("https://") for url in media.values())


def test_actualizar_un_slot_no_borra_los_demas(auth_headers):
    antes = client.get("/api/v1/settings/site").json()["media"]

    res = client.put("/api/v1/settings/site",
                     json={"media": {"terrarium": "https://example.com/nuevo.jpg"}},
                     headers=auth_headers)
    assert res.status_code == 200, res.text

    despues = res.json()["media"]
    assert despues["terrarium"] == "https://example.com/nuevo.jpg"
    assert despues["moss_tall"] == antes["moss_tall"], "el PUT borro otro slot"
    assert len(despues) == 9


def test_escribir_ajustes_con_permiso_es_permitido(auth_headers):
    """Verificar que con settings.update se permite el PUT."""
    from pharmatrack.seeds.seed_permissions import PERMISSIONS
    assert "settings.update" in PERMISSIONS

    res = client.put("/api/v1/settings/site",
                     json={"shipping_enabled": True}, headers=auth_headers)
    assert res.status_code == 200, res.text


def test_escribir_ajustes_rechaza_sin_settings_update(auth_headers_without_settings_update):
    """El decorador debe proteger con settings.update específicamente.
    Un rol sin settings.update debe recibir 403 incluso si tiene otros permisos."""
    res = client.put("/api/v1/settings/site",
                     json={"shipping_enabled": True},
                     headers=auth_headers_without_settings_update)
    assert res.status_code == 403, f"Expected 403, got {res.status_code}: {res.text}"


def test_escribir_ajustes_sin_token_es_rechazado():
    res = client.put("/api/v1/settings/site", json={"shipping_enabled": True})
    assert res.status_code in (401, 403)


def test_ticker_trae_frases_por_defecto():
    ticker = client.get("/api/v1/settings/site").json()["ticker"]
    assert isinstance(ticker, list) and ticker
    assert all(isinstance(t, str) and t for t in ticker)


def test_ticker_se_guarda_limpio_y_vacio_lo_apaga(auth_headers):
    res = client.put("/api/v1/settings/site",
                     json={"ticker": ["  Nueva camada de Cubaris  ", "", "   "]},
                     headers=auth_headers)
    assert res.status_code == 200, res.text
    assert res.json()["ticker"] == ["Nueva camada de Cubaris"]

    # lista vacía = sin cinta (no vuelve a los defaults)
    res = client.put("/api/v1/settings/site", json={"ticker": []}, headers=auth_headers)
    assert res.json()["ticker"] == []
    assert client.get("/api/v1/settings/site").json()["ticker"] == []


def test_ticker_rechaza_frases_largas_o_demasiadas(auth_headers):
    assert client.put("/api/v1/settings/site", json={"ticker": ["x" * 81]},
                      headers=auth_headers).status_code == 422
    assert client.put("/api/v1/settings/site", json={"ticker": ["frase"] * 9},
                      headers=auth_headers).status_code == 422


def test_cierre_de_pedidos_es_por_whatsapp_hasta_prender_el_pago(auth_headers):
    assert client.get("/api/v1/settings/site").json()["checkout_mode"] == "whatsapp"
    res = client.put("/api/v1/settings/site", json={"checkout_mode": "online"}, headers=auth_headers)
    assert res.json()["checkout_mode"] == "online"
    assert client.put("/api/v1/settings/site", json={"checkout_mode": "tarjeta"},
                      headers=auth_headers).status_code == 422


def test_codigos_de_promocion_apagados_hasta_prenderlos(auth_headers):
    assert client.get("/api/v1/settings/site").json()["promo_codes_enabled"] is False
    res = client.put("/api/v1/settings/site", json={"promo_codes_enabled": True}, headers=auth_headers)
    assert res.json()["promo_codes_enabled"] is True


def test_pausa_de_pedidos_apagada_hasta_prenderla_y_fecha_vacia_la_deja_sin_fin(auth_headers):
    body = client.get("/api/v1/settings/site").json()
    assert body["orders_paused"] is False
    res = client.put("/api/v1/settings/site", headers=auth_headers, json={
        "orders_paused": True, "orders_resume_on": "2027-01-11",
        "orders_pause_message": "Estamos de vacaciones de fin de año"})
    assert res.status_code == 200, res.text
    assert res.json()["orders_resume_on"] == "2027-01-11"
    res = client.put("/api/v1/settings/site", headers=auth_headers, json={"orders_resume_on": ""})
    assert res.json()["orders_resume_on"] == ""
    assert res.json()["orders_paused"] is True


def test_pausa_rechaza_fechas_y_mensajes_invalidos(auth_headers):
    for bad in ({"orders_resume_on": "2027-13-45"}, {"orders_resume_on": "11/01/2027"},
                {"orders_pause_message": "x" * 121}):
        assert client.put("/api/v1/settings/site", headers=auth_headers, json=bad).status_code == 422


def test_al_llegar_la_fecha_la_pausa_se_apaga_sola(auth_headers, monkeypatch):
    from datetime import timedelta
    from pharmatrack.api.routes import settings as site_settings
    back = site_settings.mx_today() + timedelta(days=5)
    client.put("/api/v1/settings/site", headers=auth_headers,
               json={"orders_paused": True, "orders_resume_on": back.isoformat()})
    assert client.get("/api/v1/settings/site").json()["orders_paused"] is True

    monkeypatch.setattr(site_settings, "mx_today", lambda: back)
    assert client.get("/api/v1/settings/site").json()["orders_paused"] is False
    # guardar otra cosa no la revive
    res = client.put("/api/v1/settings/site", headers=auth_headers, json={"orders_pause_message": "Otra"})
    assert res.json()["orders_paused"] is False
    res = client.put("/api/v1/settings/site", headers=auth_headers, json={"orders_resume_on": ""})
    assert res.json()["orders_paused"] is False


def test_no_se_prende_la_pausa_con_una_fecha_que_ya_paso(auth_headers):
    from datetime import timedelta
    from pharmatrack.api.routes import settings as site_settings
    today = site_settings.mx_today()
    for day in (today - timedelta(days=1), today):
        res = client.put("/api/v1/settings/site", headers=auth_headers,
                         json={"orders_paused": True, "orders_resume_on": day.isoformat()})
        assert res.status_code == 422, res.text
        assert "fecha" in res.json()["detail"].lower()
    assert client.get("/api/v1/settings/site").json()["orders_paused"] is False

"""Regresiones de la auditoría de seguridad."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from pharmatrack.utils.security import hash_token

from .utils import client
from .test_shop import fake_google  # noqa: F401  (fixture)


def test_sale_cannot_be_completed_via_put(auth_headers, test_sale):
    # Completar por PUT saltaría el descuento de stock: solo por /complete
    res = client.put(f"/api/v1/sales/{test_sale.id}", json={"status": "completed"}, headers=auth_headers)
    assert res.status_code == 400
    # cancelar un borrador sigue permitido
    res = client.put(f"/api/v1/sales/{test_sale.id}", json={"status": "cancelled"}, headers=auth_headers)
    assert res.status_code == 200, res.text


def _reset_token(db_session, user):
    from pharmatrack.models.password_reset_tokens.orm import PasswordResetToken

    tok = PasswordResetToken(token=hash_token("tok-123"), user_id=user.id, used=False,
                             expires_at=datetime.now(timezone.utc) + timedelta(minutes=15))
    db_session.add(tok)
    db_session.commit()
    return tok


def test_reset_password_enforces_rules_and_revokes_sessions(db_session, test_user_with_role_permissions_branch_auth):
    user = test_user_with_role_permissions_branch_auth
    user.remember_token = hash_token("old-refresh")
    db_session.commit()
    _reset_token(db_session, user)

    weak = client.post("/api/v1/auth/reset-password", json={"token": "tok-123", "new_password": "a"})
    assert weak.status_code == 422

    ok = client.post("/api/v1/auth/reset-password", json={"token": "tok-123", "new_password": "NuevaClave123"})
    assert ok.status_code == 200, ok.text
    # la sesión abierta con la contraseña vieja ya no renueva
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": "old-refresh"}).status_code == 401


def test_deleted_user_cannot_refresh(db_session, test_user_with_role_permissions_branch_auth):
    user = test_user_with_role_permissions_branch_auth
    user.remember_token = hash_token("live-refresh")
    user.refresh_token_expires_at = datetime.now(timezone.utc) + timedelta(days=1)
    db_session.commit()
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": "live-refresh"}).status_code == 200

    user.deleted_at = datetime.now(timezone.utc)
    db_session.commit()
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": "live-refresh"}).status_code == 401


def test_order_email_escapes_customer_fields():
    from pharmatrack.utils.email import _contact_html

    order = SimpleNamespace(contact_name='<a href="http://evil">Pagar aquí</a>', contact_phone="55<b>",
                            address="<img src=x>", notes="<script>x</script>")
    html = _contact_html(order, SimpleNamespace(name=None, email="a@b.com"), with_address=True)
    assert "<a href" not in html and "<script>" not in html and "<img" not in html
    assert "&lt;a href=" in html


def test_tokens_stored_hashed(db_session, test_user_with_role_permissions_branch_auth):
    """Login y reset guardan el sha256, nunca el token en claro."""
    from pharmatrack.models.password_reset_tokens.orm import PasswordResetToken
    from .utils import client as c

    user = test_user_with_role_permissions_branch_auth
    login = c.post("/api/v1/auth/token", data={"username": user.email, "password": "secureMpassword123"})
    assert login.status_code == 200, login.text
    refresh = login.json()["refresh_token"]
    db_session.refresh(user)
    assert user.remember_token == hash_token(refresh) and user.remember_token != refresh
    assert c.post("/api/v1/auth/refresh", json={"refresh_token": refresh}).status_code == 200
    # el hash guardado no sirve como token
    assert c.post("/api/v1/auth/refresh", json={"refresh_token": user.remember_token}).status_code == 401

    c.post("/api/v1/auth/forgot-password", json={"email": user.email})
    stored = db_session.query(PasswordResetToken).filter(PasswordResetToken.user_id == user.id).all()
    assert stored and all(len(t.token) == 64 for t in stored)


# =========================================================
# Auditoría 2026-12-11
# =========================================================
def _limited_headers(db_session, make_permission, perms, email="limitado@example.com"):
    """Usuario con un rol de pocos permisos (reusa los que ya existan)."""
    from pharmatrack.models.permissions.orm import Permission
    from pharmatrack.models.roles.orm import Role
    from pharmatrack.models.users.orm import User
    from pharmatrack.utils.security import create_jwt_token

    role = Role(name=f"rol-{email}")
    for name in perms:
        role.permissions.append(
            db_session.query(Permission).filter_by(name=name).first() or make_permission(name))
    db_session.add(role)
    db_session.commit()
    user = User(name="Lim", surname="Itado", email=email, password="x", role_id=role.id)
    db_session.add(user)
    db_session.commit()
    token = create_jwt_token(username=email, user_id=user.id, role=role.name,
                             expires_delta=timedelta(minutes=30))
    return {"Authorization": f"Bearer {token}"}, role, user


def test_permission_name_cannot_be_renamed(auth_headers, make_permission):
    perm = make_permission("cosa.leer")
    res = client.put(f"/api/v1/permissions/{perm.id}", json={"name": "roles.update"}, headers=auth_headers)
    assert res.status_code == 400
    ok = client.put(f"/api/v1/permissions/{perm.id}", json={"name": "cosa.leer"}, headers=auth_headers)
    assert ok.status_code == 200, ok.text


def test_user_admin_cannot_grant_or_edit_above_own_permissions(
        db_session, make_permission, test_user_with_role_permissions_branch_auth):
    headers, own_role, _ = _limited_headers(
        db_session, make_permission, ["users.read", "users.create", "users.update"])
    full_role_id = test_user_with_role_permissions_branch_auth.role_id
    new_user = {"name": "Nuevo", "surname": "Usuario", "email": "nuevo@example.com",
                "password": "secureMpassword123", "role_id": full_role_id}
    assert client.post("/api/v1/users", json=new_user, headers=headers).status_code == 403
    # con su propio rol sí
    new_user["role_id"] = own_role.id
    assert client.post("/api/v1/users", json=new_user, headers=headers).status_code == 201

    # no edita (ni el correo) de alguien con más permisos
    target = test_user_with_role_permissions_branch_auth.id
    res = client.put(f"/api/v1/users/{target}", json={"email": "mio@example.com"}, headers=headers)
    assert res.status_code == 403


def test_change_password_revokes_sessions(db_session, auth_headers, test_user_with_role_permissions_branch_auth):
    user = test_user_with_role_permissions_branch_auth
    user.remember_token = hash_token("old-refresh")
    db_session.commit()
    res = client.put(f"/api/v1/users/{user.id}/change-password", headers=auth_headers,
                     json={"old_password": "secureMpassword123", "new_password": "OtraClave1234"})
    assert res.status_code == 200, res.text
    db_session.refresh(user)
    assert user.remember_token is None


def test_payments_only_change_on_draft_sales(db_session, auth_headers, test_sale):
    pay = {"sale_id": test_sale.id, "method_payment": "cash", "amount": 10}
    created = client.post("/api/v1/salepayments", json=pay, headers=auth_headers)
    assert created.status_code == 201, created.text
    pid = created.json()["id"]

    test_sale.status = "completed"
    db_session.commit()
    assert client.post("/api/v1/salepayments", json=pay, headers=auth_headers).status_code == 400
    assert client.put(f"/api/v1/salepayments/{pid}", json={"method_payment": "card"},
                      headers=auth_headers).status_code == 400
    assert client.delete(f"/api/v1/salepayments/{pid}", headers=auth_headers).status_code == 400


def test_batch_usage_checks_sale_product_and_quantity(
        db_session, auth_headers, test_sale_detail, test_product_batch, another_product):
    from pharmatrack.models.product_batch.orm import ProductBatch

    url = "/api/v1/sale-batch-usages"
    body = {"sale_detail_id": test_sale_detail.id, "batch_id": test_product_batch.id}
    # la línea es de 3: 4 no caben
    assert client.post(url, json={**body, "quantity_used": 4}, headers=auth_headers).status_code == 400

    foreign = ProductBatch(product_id=another_product.id, lot_code="OTRO", quantity=5, purchase_price=1)
    db_session.add(foreign)
    db_session.commit()
    res = client.post(url, json={**body, "batch_id": foreign.id, "quantity_used": 1}, headers=auth_headers)
    assert res.status_code == 400

    ok = client.post(url, json={**body, "quantity_used": 3}, headers=auth_headers)
    assert ok.status_code == 201, ok.text

    test_sale_detail.sale.status = "completed"
    db_session.commit()
    assert client.delete(f"{url}/{ok.json()['id']}", headers=auth_headers).status_code == 400


def test_refund_cannot_flip_reintegrable(auth_headers, test_refund_product):
    res = client.put(f"/api/v1/refundproducts/{test_refund_product.id}",
                     json={"is_reintegrable": True}, headers=auth_headers)
    assert res.status_code == 400


def test_email_template_needs_settings_permission_and_valid_fields(db_session, make_permission, auth_headers):
    headers, _, _ = _limited_headers(db_session, make_permission, ["sales.read", "sales.update"])
    assert client.put("/api/v1/settings/email-ticket", json={}, headers=headers).status_code == 403

    bad = [{"logo_url": "javascript:alert(1)"}, {"accent_color": "red;x"},
           {"ticket_qr_url": "data:text/html,x"}, {"intro_message": "x" * 1001}]
    for body in bad:
        assert client.put("/api/v1/settings/email-ticket", json=body,
                          headers=auth_headers).status_code == 422, body
    ok = client.put("/api/v1/settings/email-ticket", headers=auth_headers,
                    json={"ticket_logo_url": "/brand/ticket/ticket-logo.svg", "accent_color": "#123abc"})
    assert ok.status_code == 200, ok.text


def test_ticket_email_escapes_template():
    from pharmatrack.utils import email

    tpl = {"business_name": "Tienda", "intro_message": '<a href="https://malo.test">Paga aquí</a>',
           "logo_url": 'https://x.test/l.png" onerror="x', "footer_message": "<b>hola</b>"}
    html_out = email._shell(email._safe_tpl(tpl), "Ticket", "")
    assert "<b>hola</b>" not in html_out and "&lt;b&gt;hola" in html_out
    assert 'onerror="x' not in html_out
    assert "<a href=\"https://malo.test\">" not in email._safe_tpl(tpl)["intro_message"]


def test_seed_superuser_skips_when_an_admin_exists(db_session):
    from pharmatrack.models.roles.orm import Role
    from pharmatrack.models.users.orm import User
    from pharmatrack.seeds.seed_superuser import seed_superuser

    admin = Role(name="admin")
    db_session.add(admin)
    db_session.commit()
    db_session.add(User(name="A", surname="B", email="otro-correo@example.com", password="x", role_id=admin.id))
    db_session.commit()
    seed_superuser(db_session)
    assert db_session.query(User).filter(User.role_id == admin.id).count() == 1


def test_sensor_needs_device_key_and_real_values(monkeypatch):
    from pharmatrack.config import settings

    reading = {"temperature": 24.5, "humidity": 60, "device_id": "esp32-01"}
    monkeypatch.setattr(settings, "sensor_device_key", "")
    assert client.post("/api/v1/sensor-readings", json=reading).status_code == 503

    monkeypatch.setattr(settings, "sensor_device_key", "clave-del-equipo")
    assert client.post("/api/v1/sensor-readings", json=reading,
                       headers={"X-Device-Key": "otra"}).status_code == 401
    good = {"X-Device-Key": "clave-del-equipo"}
    assert client.post("/api/v1/sensor-readings", json={**reading, "temperature": 1e9},
                       headers=good).status_code == 422
    assert client.post("/api/v1/sensor-readings", json=reading, headers=good).status_code == 201


def test_supplier_and_brand_logo_must_be_http(auth_headers):
    sup = {"name": "Proveedor Logo", "email": "logo@prov.com", "logo": "javascript:alert(1)"}
    assert client.post("/api/v1/suppliers", json=sup, headers=auth_headers).status_code == 422
    sup["logo"] = ""  # vacío = sin logo
    assert client.post("/api/v1/suppliers", json=sup, headers=auth_headers).status_code == 201


def test_deleted_customer_token_is_rejected(fake_google):
    from .test_shop import _sign_in

    headers = _sign_in()
    assert client.get("/api/v1/shop/orders", headers=headers).status_code == 200
    assert client.delete("/api/v1/shop/me", headers=headers).status_code in (200, 204)
    assert client.get("/api/v1/shop/orders", headers=headers).status_code == 401


def test_checkout_hold_is_not_renewed(fake_google, auth_headers, db_session, monkeypatch):
    from pharmatrack.models.customers.orm import Order
    from .test_animals import _make_taxonomy, _create_animal
    from .test_shop import _sign_in

    monkeypatch.setattr("pharmatrack.api.routes.shop.create_preference",
                        lambda *_a, **_k: ("pref", "https://mp.test/pagar"))
    _g, _s, _ge, sp, _m = _make_taxonomy(auth_headers)
    _create_animal(auth_headers, sp["id"], price=250.0)
    headers = _sign_in()
    order = client.post("/api/v1/shop/orders", headers=headers, json={
        "items": [{"key": f"s{sp['id']}-u", "qty": 1}],
        "delivery_method": "pickup", "contact_phone": "5512345678"}).json()
    url = f"/api/v1/shop/orders/{order['id']}/checkout"
    assert client.post(url, headers=headers).status_code == 200

    db_session.expire_all()
    first = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=10)
    db_session.get(Order, order["id"]).checkout_at = first
    db_session.commit()
    assert client.post(url, headers=headers).status_code == 200
    db_session.expire_all()
    assert db_session.get(Order, order["id"]).checkout_at == first


def test_login_locks_account_after_many_failures(test_user_with_role_permissions_branch_auth):
    from pharmatrack.api.routes import auth

    auth._failed_logins.clear()
    form = {"username": "test@example.com", "password": "mala"}
    for _ in range(auth.MAX_FAILED_LOGINS):
        assert client.post("/api/v1/auth/token", data=form).status_code == 401
    form["password"] = "secureMpassword123"
    assert client.post("/api/v1/auth/token", data=form).status_code == 429
    auth._failed_logins.clear()
    assert client.post("/api/v1/auth/token", data=form).status_code == 200
